"""The owner's monitoring rules: off while converting, back as it was unless it succeeded."""
from test_arr import clip, convert, env, radarr, sonarr  # noqa: F401  (fixtures)

from zilcho_forge.arr import ArrService
from zilcho_forge.jobqueue import JobOptions
from zilcho_forge.options import ConvertOptions


def monitored(radarr):
    return radarr.movies[0]["monitored"]


def switch(radarr, value):
    radarr.movies[0]["monitored"] = value


def test_switched_on_during_the_run_is_switched_off_again_at_success(env, radarr):
    env.arr.protect(1, env.video, True)
    assert monitored(radarr) is False
    switch(radarr, True)
    env.arr.finished(1, env.video)
    assert monitored(radarr) is False
    env.arr.restored(1)
    assert monitored(radarr) is True


def test_what_was_off_is_never_switched_on(env, radarr):
    switch(radarr, False)
    for end in (env.arr.failed, env.arr.check, env.arr.restored):
        env.arr.protect(1, env.video, True)
        end(1)
        assert monitored(radarr) is False


def test_interrupted_job_is_restored_at_start_up_and_protected_again(env, radarr):
    ids = env.queue.enqueue([env.video], JobOptions("hevc", "cpu",
                                                    convert=ConvertOptions(unmonitor=True)))
    env.db.update_job(ids[0], status="running")
    env.arr.protect(ids[0], env.video, True)
    assert monitored(radarr) is False
    env.queue.cleanup_temp()  # what happens when the app starts again
    assert monitored(radarr) is True and env.db.job(ids[0]).status == "queued"
    env.arr.protect(ids[0], env.video, True)
    assert monitored(radarr) is False
    env.queue.cancel(ids[0])
    assert monitored(radarr) is True


def test_clearing_a_failed_job_checks_monitoring_again(env, radarr):
    env.video.write_bytes(b"not a video")
    job = convert(env)
    assert job.status == "failed" and monitored(radarr) is True
    switch(radarr, False)  # something changed it when it should not have
    env.queue.remove([job.id])
    assert monitored(radarr) is True


def test_clearing_history_never_undoes_a_successful_conversion(env, radarr):
    job = convert(env)
    assert job.status == "done"
    env.queue.remove([job.id])
    assert env.arr.check(job.id) == [] and monitored(radarr) is False


def test_restore_is_retried_until_the_app_answers(env, radarr):
    env.arr.protect(1, env.video, True)
    radarr.down = True
    env.arr.failed(1)
    assert env.arr.status()["pending"] == 1
    radarr.down = False
    env.arr.retry()
    assert monitored(radarr) is True and env.arr.status()["pending"] == 0


def test_a_queue_pause_changes_nothing(env, radarr):
    env.arr.protect(1, env.video, True)
    env.queue.pause()
    assert monitored(radarr) is False


def test_episodes_follow_the_same_rules(env, sonarr):
    env.arr.save("radarr", "", None)
    env.arr.save("sonarr", sonarr.url, "secretkey123")
    path = "/media/tv/Show/Season 1/Show.S01E01.mp4"
    first = sonarr.episodes[0]
    env.arr.protect(5, path, True)
    assert first["monitored"] is False and sonarr.episodes[1]["monitored"] is True
    first["monitored"] = True
    env.arr.finished(5, path)
    assert first["monitored"] is False
    env.arr.restored(5)
    assert first["monitored"] is True


def test_an_old_failure_cannot_undo_a_newer_conversion(env, radarr):
    env.arr.protect(1, env.video, True)
    env.arr.failed(1)
    env.arr.protect(2, env.video, True)
    env.arr.finished(2, env.video)
    assert monitored(radarr) is False
    assert env.arr.check(1) == [] and monitored(radarr) is False
    env.arr.restored(2)
    assert monitored(radarr) is True


def test_a_newer_job_inherits_a_restore_that_is_still_waiting(env, radarr):
    env.arr.protect(1, env.video, True)
    radarr.down = True
    env.arr.failed(1)  # monitoring is still off and the restore is waiting
    radarr.down = False
    env.arr.protect(2, env.video, True)
    env.arr.retry()
    assert monitored(radarr) is False  # the old restore no longer fires over job 2
    env.arr.failed(2)
    assert monitored(radarr) is True
