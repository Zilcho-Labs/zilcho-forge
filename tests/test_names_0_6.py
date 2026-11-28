"""Release group, details inside the video, and renaming earlier files."""
import shutil
import subprocess
import json

from test_arr import clip, convert, env, radarr, sonarr  # noqa: F401  (fixtures)

from zilcho_forge import naming, prefs, relabel, tags
from zilcho_forge.arr import ArrClient
from zilcho_forge.probe import probe


def test_names_end_with_a_hyphen_and_the_group():
    assert naming.new_stem("Heat (1995) Bluray-1080p", 1920, 800, "hevc") == \
        "Heat.1995.1080p.BluRay.H265-ZilchoForge"
    assert naming.new_stem("Heat.1995", 1920, 800, "hevc", "Mine") == "Heat.1995.1080p.H265-Mine"
    assert naming.new_stem("Heat.1995.1080p.H265-ZilchoForge", 1920, 800, "hevc") == \
        "Heat.1995.1080p.H265-ZilchoForge"
    assert naming.new_stem("Heat.1995", 1920, 800, "hevc", movie_id="[imdbid-tt0113277]") == \
        "Heat.1995.[imdbid-tt0113277].1080p.H265-ZilchoForge"
    assert "imdb" not in naming.new_stem("Show.S01E02", 1280, 720, "hevc",
                                         movie_id="[imdbid-tt1]")


def test_only_safe_release_groups_are_accepted():
    assert prefs.valid_group("ZilchoForge")
    for bad in ("", "a b", "../x", "a/b", "x" * 31, "a-b", "name\\n"):
        assert not prefs.valid_group(bad), bad


def test_tags_and_id_styles():
    movie = {"title": "2 Guns", "year": 2013, "imdb": "tt1272878", "tmdb": 136400}
    made = tags.build(movie, "Mine")
    assert made["title"] == "2 Guns" and made["DATE_RELEASED"] == "2013"
    assert made["IMDB"] == "tt1272878" and made["TMDB"] == "movie/136400"
    assert made["RELEASE_GROUP"] == "Mine" and made["comment"] == ""
    assert tags.build(None, "Mine") == {} and tags.build({"title": ""}, "Mine") == {}
    special = tags.build({"title": "Pilot", "show": "Show", "season": 0, "episode": 2}, "M")
    assert special["season_number"] == "0" and special["episode_sort"] == "2"
    assert tags.movie_id(movie, "jellyfin") == "[imdbid-tt1272878]"
    assert tags.movie_id(movie, "plex") == "{imdb-tt1272878}"
    assert tags.movie_id(movie, "off") == "" and tags.movie_id({"imdb": "../x"}, "plex") == ""
    assert tags.movie_id({**movie, "show": "S"}, "plex") == ""


def test_episode_details_come_from_sonarr(sonarr):
    sonarr.episodes[0].update(seasonNumber=1, episodeNumber=1, title="Pilot")
    sonarr.series[0].update(title="Show", year=2001, imdbId="tt9", tvdbId=77)
    got = ArrClient("sonarr", sonarr.url, "secretkey123").details({"id": 3, "episodes": [301]})
    assert got == {"title": "Pilot", "show": "Show", "year": 2001, "imdb": "tt9", "tvdb": 77,
                   "season": 1, "episode": 1}


def _inside(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags", "-of",
                          "json", str(path)], capture_output=True, text=True, check=True)
    return {k.lower(): v for k, v in json.loads(out.stdout)["format"].get("tags", {}).items()}


def test_a_conversion_writes_radarr_details_and_the_group(env, radarr):
    radarr.movies[0].update(title="Heat", year=1995, imdbId="tt0113277", tmdbId=949)
    prefs.save(env.db, prefs.Prefs(release_group="Mine", id_in_name="jellyfin",
                                   quality_score=False))
    job = convert(env, rename=True)
    assert job.status == "done", job.reason
    new = next(env.video.parent.glob("*.mkv"))
    assert new.name.startswith("Heat.1995.[imdbid-tt0113277].") and new.stem.endswith("-Mine")
    found = _inside(new)
    assert found["title"] == "Heat" and found["imdb"] == "tt0113277"
    assert found["release_group"] == "Mine"


def test_renaming_earlier_files_keeps_restore_working(env, radarr):
    job = convert(env, rename=True)
    assert job.status == "done"
    new = next(env.video.parent.glob("*.mkv"))
    old_style = new.with_name(new.stem.rsplit("-", 1)[0] + ".ZilchoLabs.mkv")
    new.rename(old_style)
    old_srt = old_style.with_suffix(".en.srt")
    old_srt.write_text("x", encoding="utf-8")
    env.db.delete_file(new)
    env.db.upsert_file(probe(old_style), state="done")
    item = env.db.review_items("waiting")[0]
    env.db.update_review_item(item.id, final_path=str(old_style),
                              renamed=[{"from": str(item.renamed[0]["from"]),
                                        "to": str(old_style)}])
    # Radarr knows the file by the old name
    radarr.movies[0]["movieFile"]["relativePath"] = old_style.name
    found = relabel.plan(env.db, env.app.state.settings.library_roots)
    assert [f["new_name"] for f in found] == [old_style.name.replace(".ZilchoLabs",
                                                                     "-ZilchoForge")]
    before = len(radarr.commands())
    out = relabel.apply(env.db, env.app.state.settings, [found[0]["path"]], env.arr)
    assert out == {"renamed": 1, "warnings": []}
    renamed = old_style.with_name(found[0]["new_name"])
    assert renamed.exists() and renamed.with_suffix(".en.srt").exists()
    assert env.db.get(renamed).state == "done" and env.db.get(old_style) is None
    assert len(radarr.commands()) == before + 1
    res = env.app.state.review.restore(item.id)
    assert res.ok, res.reason
    assert env.video.exists() and not renamed.exists()


def test_the_api_refuses_a_bad_group_and_keeps_unsent_choices(env):
    r = env.client.put("/api/preferences", json={"release_group": "a b"})
    assert r.status_code == 400
    r = env.client.put("/api/preferences", json={"release_group": " Mine "})
    assert r.json()["release_group"] == "Mine"
    r = env.client.put("/api/preferences", json={"gpu_decode": False})
    assert r.json()["release_group"] == "Mine" and r.json()["gpu_decode"] is False
    assert env.client.get("/api/relabel").json() == {"count": 0, "files": []}
