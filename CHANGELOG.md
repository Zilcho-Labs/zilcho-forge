# Changelog

What changed in each version of Zilcho Forge Media, newest first. The version shown at the
bottom of every page comes from `zilcho_forge/__init__.py`. How and when to raise it is in
[VERSIONING.md](VERSIONING.md).

## 1.3.1 (December 6, 2026)

- After a conversion or restore, Forge now checks that Sonarr or Radarr lists the new file for the right movie or episodes. If the app still shows another file, or its rescan never finishes, the job gets a warning that names the file so you can check it there.

## 1.3.0 (December 6, 2026)

- Selecting folders or files in Library now opens a floating bottom action bar (Try First, Start, Clear) so you do not have to scroll back to the top on long libraries.
- History now has filter chips (All, Done, Repaired, Failed, Removed) and a filename search box.
- Help bubbles ("?") flip downward when near the top of the screen so they never clip off-screen, mobile headers and tabs are more compact with single-row scrollable tabs, and Settings includes a quick link to open Zilcho Subs once connected.

## 1.2.1 (December 5, 2026)

- Forge can recover a conversion shortened by an excluded subtitle track after checking the full picture and selected audio. Verified repairs have a purple note in History and Waiting to Delete, with a purple border on the waiting item.

## 1.2.0 (December 3, 2026)

- Choose Select Folders, then click or tap anywhere on a folder card to select or deselect it. Choose Done Selecting to return to browsing with your picks intact.
- Jump to Top appears after you scroll past one screen and returns you to the top with your selections intact.

## 1.1.5 (December 3, 2026)

- Convert and Redo show exact encoder quality values from 14 to 36. Choose Match Source, 8-bit, or 10-bit where available. Forge checks the requested bit depth and protects HDR sources from forced 8-bit output.
- Compare can encode a 10-second test from the held original and compare it with the current library copy. If you prefer the test, queue a full redo using the tested settings.
- Waiting to Delete uses larger red text for conversions that saved no space and shows how much larger the new video is.
- A matching original that reappears after deletion returns to Waiting to Delete as a locked item so you can compare and retry safely.

## 1.1.4 (December 2, 2026)

- Redo a conversion from its held original in Waiting to Delete or Compare. Choose picture quality, video format, encoder, and supported speeds. The current library copy stays available until the redo passes verification.
- Lock originals you want to keep for testing. Delete All Unlocked asks for confirmation and keeps locked originals, originals in use by a redo, and originals whose converted copies fail the safety check.
- A manually paused queue stays paused when Forge restarts.

## 1.1.3 (December 1, 2026)

- A conversion can now finish when an excluded audio track ran past the end of the movie, after Forge verifies that the complete picture and requested tracks are present. A purple note in History and Waiting to Delete explains what happened.
- The same note identifies successful recoveries that required retrying with the processor after a playback or timing problem, or converting incompatible subtitles to SRT.
- Unresolved length differences report both durations and keep the original in place.

## 1.1.2 (November 30, 2026)

- Fixed conversions that failed when embedded cover images were sent to the movie encoder. Forge keeps the cover images in the original file and omits them from the new video.
- Queue and History now show expandable technical details for failed jobs when Forge has them. Forge also saves errors from the playback check and identifies Intel Quick Sync encoder startup failures.
- Forge explains detected timestamp errors and tells you to try a clean copy when it finds damaged video data in the original.

## 1.1.1 (November 28, 2026)

- **More thorough Quiet Audio checks and louder auto-boost target.** Now samples nine 15-second clips across each video (every 10% from 10% to 90%) so a couple of loud action scenes cannot hide a quiet movie. Raised the quiet cutoff from -22 to -20 LUFS, raised the target loudness from -18 to -16 LUFS, and raised the auto-boost cap from +12 dB to +16 dB.
- **Better quiet-dialogue leveling without clipping.** Fixed the filter order when volume boost and **Even out volume** are used together (boost and peak-limit first, then smooth dynamic leveling) so quiet dialogue is lifted cleanly without distorting loud action scenes. Auto-boost also turns on gentle volume leveling automatically when a quiet movie has a very wide gap between quiet and loud scenes, and **Quiet Audio Check** now includes an **Even out volume (lifts quiet dialogue)** checkbox beside **Boost Selected**.
- **Cleanly re-boost already-adjusted files.** Running a boost or volume leveling again on a file Forge already adjusted now replaces the earlier Forge audio track using the untouched original track (never stacking boosts on top of boosts), while still skipping files whose existing Forge track is already loud enough.

## 1.1.0 (November 28, 2026)

- **Auto audio check and boost.** Added **Auto (boost quiet audio)** to Volume boost (Convert
  options, Settings defaults, Rules and Try First). Samples five 15-second clips across the video
  using EBU R128 loudness analysis (median across non-silent clips so a single loud action scene
  cannot hide a quiet mix), leaves normal-volume tracks untouched, and adds a safely peak-limited
  boosted AAC default track (keeping the original intact) when audio is below -22 LUFS.
- **Audio-only pass with smart skip.** Renamed *Clean up tracks only* to **Audio & tracks only
  (keep video)** so you can check and boost already-converted or non-converted movies without
  re-encoding video. When an MKV's audio is already normal and no other track changes apply, Forge
  skips rewriting the file completely.
- **Quiet Audio Check in Library Health.** New background audio volume scanner (pauses during
  conversions, skips already-checked unchanged files) that lists quiet videos sorted quietest first
  with one-click **Boost Selected** queuing.
- **Loudness readouts.** Measured loudness and applied boost now appear in History, Waiting to
  Delete, and Try First.
- **Multi-Restore in Waiting to Delete.** Added **Restore Selected** alongside **Delete Selected**
  so admins can restore multiple originals at once with confirmation and safe-move checks.

## 1.0.1 (November 28, 2026)

- **Much faster folder browsing on large libraries.** Opening folders now uses indexed database range lookups, skips loading nested subfolders during folder refresh, skips unpacking audio/subtitle track lists for the folder grid, and caches size-estimate curves across files.

## 1.0.0 (November 28, 2026)

- **First public release for Unraid Community Applications.**
- **Stronger password rules and live strength meter.** Passwords now require at least 8 characters
  (12+ recommended; 16+ is Super Strong) with uppercase, lowercase, number and symbol, plus a live
  strength bar and checklist everywhere a password is chosen.
- **Public release packaging.** Added `ca_profile.xml`, GPLv3 corresponding source bundle tooling,
  clean public export privacy checks, and refreshed Unraid template and documentation.

## 0.14.0 (November 27, 2026)

- **Compare on-picture slider and Side by Side view.** In both Compare and Try First, drag or click
  directly on the picture to slide between Original and New, or switch to **Side by Side** to see
  both full pictures next to each other. Your choice is remembered.
- **Glowing folders front and center.** The Convert box now collapses to a compact one-line summary
  bar with Start and Try First right beside it (click **Conversion Options** to expand).
- **Quick folder filter and clickable colour legend.** Filter folders and files by name next to
  **Hide completed**, or click any colour in the legend to show only folders of that colour.
- **Settings categories and Queue count.** Filter Settings by **Conversion**, **Connections &
  Schedule**, or **People & Server**, and see converting/waiting counts right in the Queue header.

## 0.13.0 (November 27, 2026)

- **One clean video engine.** Converting, checking and picture quality scoring (VMAF) now all use
  one clean GPLv3 build of official FFmpeg 8.1.3 (no non-free FDK AAC library, no second static
  scoring converter). Supports Intel QuickSync, VAAPI, NVIDIA NVENC, H.264, H.265, AV1 and VMAF.
- **GPL-3.0 licence and About & Licences.** Zilcho Forge Media is now licensed under GNU GPL v3 or
  later, with `THIRD_PARTY_NOTICES.md`, automatic container licence collection and an **About &
  Licences** screen in the footer.

## 0.12.0 (November 27, 2026)

- **Hide completed** on the Library: hides folders and files already in the format chosen
  under Convert to. A line says how much is hidden; Select All and Start leave it alone.

## 0.11.2 (November 27, 2026)

- **New icon:** the green ZL icon with the glowing border.

## 0.11.1 (November 27, 2026)

- **Now watching** is now the same width as the rest of the page on wide screens.

## 0.11.0 (November 27, 2026)

- **New videos appear by themselves.** Opening a folder reads what is new in it, and Forge
  checks the library every 15 minutes (switch it off under Settings, Library and Hardware).
- **Now watching** at the top of the Library shows admins what the media servers are playing.
  Watched videos are marked **Being watched** for everyone.
- A watched file can still be queued: it keeps its place and converts after playback stops.

## 0.10.0 (November 27, 2026)

- **Keep converting while something else is playing**, a new switch under Settings, Media
  Servers. Off by default. Only the file being watched or paused waits.
- **A file being watched is no longer replaced.** If you press play during its conversion,
  Forge waits until you stop before swapping in the new video.
- **Test Connection** says whether the media server tells Forge which file is playing.
- **Select All** and **Clear All** above the language lists under Settings.

## 0.9.0 (November 26, 2026)

- **Sign-in.** Everyone signs in. The first person makes the **super admin** account with a
  one-time setup code from the server.
- **Admins and users.** Users browse, use Try First, convert and manage their own jobs. Only
  admins change settings, manage people and delete or restore originals.
- **Passwords.** Temporary passwords are sent by email or message, or shown to the admin.
  "Forgot password" links, admin reset, and **Sign Out My Other Devices**.
- **Two-step codes**, optional, from an authenticator app, with backup codes.
- **My Account** for your name, email, password and your own alerts.
- Going back to 0.8 needs the App Data backup taken before upgrading.

## 0.8.0 (November 26, 2026)

- **Try First.** Select one video to make short samples with your chosen settings, compare
  them with the original, see the expected size and a picture score, then convert.
- **Notifications.** Be told by email or another service when files are ready to check, a
  conversion fails, the queue finishes, the drive is low on space or a connection stops.
- **Better size estimate.** It now looks at how bulky each video is and learns from your own
  conversions and samples. Folders show a likely range.
- Going back to 0.7 needs the App Data backup taken before upgrading.

## 0.7.0 (November 26, 2026)

- **Rules.** New files that match your folder, size and format can be queued by themselves
  after a waiting period (7 days by default). Each file is queued once.
- **Subtitles from Zilcho Subs.** Ask for missing subtitles: convert at once and add a
  subtitle file, or create them first and put them inside the video. Needs Zilcho Subs 0.16.
- **Widescreen videos** are labelled by their usual name, such as 1080p.
- Going back to 0.6 needs the App Data backup taken before upgrading.

## 0.6.0 (November 26, 2026)

- **Sonarr and Radarr monitoring** goes back to how you had it if a conversion fails, is
  cancelled or is interrupted, and when you restore an original. It stays off after a success.
- **Your release group.** New names end with a hyphen and your group (default `ZilchoForge`).
  Videos that Sonarr or Radarr know get their title, year and ID numbers written inside.
  Movie IDs can be added to file names. Files named by earlier versions can be renamed.
- **Schedule.** Mark the hours in which new work may start.
- **Media servers.** No new conversion starts while Jellyfin, Emby or Plex is playing.
- **Compare.** See matching pictures and short clips of an original and its new video before
  deleting it.
- Going back to 0.5 needs the App Data backup taken before upgrading.

## 0.5.0 (November 26, 2026)

- **New video engine.** Converting and checking now use Jellyfin's ffmpeg.
- **Uses less processor.** The graphics chip can also read the original video while it converts,
  with the processor taking over if that does not work. There is a switch in Settings.
- **Clear progress.** A conversion shows each stage with its own progress: converting, checking,
  scoring and saving.
- **Quality score.** Each new video is compared with the original on short samples and rated,
  shown on Waiting to Delete and History. There is a switch in Settings.
- **Library scan** can be paused, resumed and cancelled.
- **Health page.** Lists unreadable files, missing sound or languages, likely duplicates and video
  formats, with an optional damage check that reads whole files. It only reports.
- **Space savings** in History, by show or movie and by month.
- Includes the processor core change from 0.4.1.
- Going back to 0.4 needs the App Data backup taken before upgrading.

## 0.4.1 (November 25, 2026)

- **All processor cores are used by default.** Limit them with CPU Pinning or `--cpus` in the
  container's advanced settings. A number in "CPU threads per job" still works.

## 0.4.0 (November 25, 2026)

- **Queue controls.** Select one or many items to move or remove them, drag to reorder, and
  clear the queue (the file being converted continues). A Back button sits beside the folders.
- **History.** Finished conversions leave the queue and are listed in History, which shows what
  happened to each original. **Waiting to Delete** is highlighted while it holds files.
- **Renaming.** Converted files can be given a clear name, for example
  `Movie.2013.1080p.BluRay.H265.ZilchoLabs`, with a preview before starting. Restoring the
  original brings back the old name.
- **Sonarr and Radarr.** Connect them in Settings. Forge can stop them monitoring a converted
  file and asks them to rescan it.
- **Version number on every page.** Screen files are checked with the server after an update,
  so an old copy is no longer shown.
- Wording and capital letters made consistent.

## 0.3.0 (November 25, 2026)

- Help bubbles explaining the graphics chip and processor choices.
- Settings shows your computer and a recommended setup.
- Step marks under the Speed and Quality sliders.

## 0.2.0 (November 25, 2026)

- Speed and quality choices, language selection, subtitle packing, louder and evened-out sound,
  and a Settings tab. Old videos are no longer deleted during conversion.

## 0.1.1 (November 25, 2026)

- Waiting folder: old videos are kept until you delete or restore them.

## 0.1.0 (November 25, 2026)

- First version: library scan, space estimates and safe conversion.
