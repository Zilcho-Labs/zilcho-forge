# Zilcho Forge Media

Zilcho Forge Media shrinks your movie and TV library. It scans your folders, shows how much space you could save, and converts videos to H.265 (also H.264, and AV1 where your hardware supports it). It runs as a Docker container on Unraid and has a web page you use from any browser.

## Install on Unraid

Install **Zilcho Forge Media** from Unraid **Community Applications** (Apps tab), or manually using `unraid/zilcho-forge.xml` from this repository:

1. In Unraid, open **Apps** and search for **Zilcho Forge Media** (or under **Docker**, click **Add Container** with the template from `unraid/zilcho-forge.xml`).
2. Check the paths:
   - App Data (`/config`): settings and history.
   - Temp folder (`/temp`): a fast drive for work-in-progress files. The NVMe cache is ideal. It needs room for your biggest file.
   - Waiting to Delete folder (`/review`): where old videos wait after a conversion (see "Testing before you delete"). Pick a folder **outside** your media folders. The template default is `/mnt/user/forge-waiting-to-delete`.
   - Media (`/media`): your library. **Converting replaces files in this folder.** Pick your movies and shows share, not the whole array. The template default is `/mnt/user/media`; if your share has a different name, change it in the template.
3. Leave `/dev/dri` in place if you have an Intel or AMD GPU (hardware encoding). Remove it otherwise.
4. Forge uses every processor core by default. To limit it, switch on **Advanced View** and use **CPU Pinning**, or add for example `--cpus=3` to **Extra Parameters**; Forge sizes its work to the limit. The template limits memory to 6 GB (`--memory`).
5. Apply, then open the Web UI (port 8787 by default).

## First steps

1. Press **Scan library**. Nothing is changed by a scan.
2. Browse your folders. Each one has a colour (below) and an estimate of the space you could save.
3. Pick a folder or files, choose the format (and any other options), and press Start.
4. Watch the queue. Pause or cancel at any time.

## Signing in

Everyone signs in. The first time (also right after upgrading), Forge asks for a **setup code**
to create the super admin. Find it in the container log (in Unraid, click the Forge icon, then
**Logs**) or in `setup-code.txt` in the App Data folder. Conversions and rules keep running
while this waits.

| | User | Admin |
|---|---|---|
| Browse, history, health report, Try First, convert, compare, start a scan | Yes | Yes |
| Cancel, remove or retry jobs | Own | All |
| Pause or reorder the queue; pause or cancel a scan | No | Yes |
| Delete or restore originals; settings, rules, connections, people | No | Yes |

- **Passwords:** require at least 8 characters (12+ recommended; 16+ is Super Strong) with an
  uppercase letter, a lowercase letter, a number and a symbol, shown with a live strength meter
  and checklist while typing.
- **Adding people:** under **Settings**, People. Their temporary password (good for 72 hours)
  is sent to their email or message address, or shown to you once. They choose their own at
  first sign-in. Only the super admin can change the super admin account, the email setup and
  the Forge web address (password links depend on them).
- **Forgot password:** appears on the sign-in screen once email is set up and the **Forge Web
  Address** is saved. The link works once, for an hour.
- **Two-step codes:** under **My Account**. Recommended for admins. Save the backup codes.
- A signed-in device stays signed in for 30 days after its last use. Five wrong passwords
  make that address wait 15 minutes. Many wrong tries from elsewhere also hold an account, but
  not on a device you have already signed in on.

**Super admin locked out?** Open the container's console and run:

```
python -m zilcho_forge reset-super-admin
```

It prints a temporary password, turns two-step codes off and signs the account out everywhere.
`python -m zilcho_forge status` prints how many jobs are queued and running.

### Reaching Forge from outside your home

Forge does not provide HTTPS itself. **Never forward its port straight to the internet.** Put
something that provides HTTPS in front of it, for example a Cloudflare Tunnel or a reverse
proxy with a certificate, and save that address under **Settings**, Forge Web Address. Inside
your home, plain HTTP means passwords cross your network unencrypted, as with most home apps.

## Conversion options

The **Settings** tab holds the choices new conversions start from. The Convert box on the Library page starts from them, and anything you change there applies to that one batch only. Files already waiting in the queue keep the choices they were added with.

- **Graphics chip or processor.** These graphics features work if your processor has built-in graphics or the computer has a graphics card, and the container is allowed to use it. The graphics chip is much faster and uses less power but makes bigger files; the processor is slower but makes smaller files at similar quality. In Settings, "Use the graphics chip" turned off means the processor only. When it is on, the Convert box lets you pick either.
- **Recommended setup.** Settings shows the processor and graphics found (inside Docker some details, such as an Intel or AMD model name, cannot be read) and suggests choices. "Fill in these settings" only fills the form; nothing is kept until you press Save.
- **Speed** (very fast to very slow, normally Medium). Slower usually means a smaller file at the same quality. With a graphics chip only the speeds that passed a test on your machine are offered; some chips have no speed setting at all.
- **Quality** (Smallest file, Smaller, Balanced, Better, Best). Balanced is the recommended value. The same word does not give identical results on the processor and on a graphics chip.
- **Languages to keep**, for audio and for subtitles. Tracks without a language show as "Unknown". A video that would be left with no sound keeps all of its sound. If some files have not been checked for languages yet (for example straight after upgrading), run **Scan library**; until then every language is kept.
- **Pack subtitle files** puts `.srt` and `.ass` files with the same name as the video inside it, where you can still switch them on and off. The loose files stay where they are unless you also tick the box that moves them to the waiting folder (only offered when that folder works). Subtitle files must be saved as UTF-8, otherwise that file is not converted and nothing is changed.
- **Even out loud and quiet scenes** and **Make it louder** add an extra sound track with the change and make it the one that plays. The original sound stays. Surround extras such as Atmos stay only on the original track.
- **Just clean up streams** applies the language, subtitle and sound choices without re-making the picture. A normal format conversion skips files that are already in that format.

Which setup should I use?

| You want | Choose |
|---|---|
| The smallest files | Processor, speed Slow or Very slow, quality Smaller or Smallest file. Expect it to take many times longer. |
| A good balance | Processor, Medium, Balanced. |
| Speed and little power use | Graphics chip, Medium, Balanced. Files come out a bit bigger. |

Lower quality makes smaller files by throwing away more picture detail. Try one episode and watch it before doing a whole show. The space estimates are rough guesses.

## Progress, quality score and graphics reading

A running conversion shows its stage with its own progress: **Converting**, **Checking** (the whole new picture is played through), **Scoring** and **Saving**.

Two switches under **Settings**, Conversion Options, both on by default:

- **Let the graphics chip read the original video.** Used when the graphics chip converts with QuickSync or VAAPI. It uses much less processor and is not noticeably faster. MPEG-4 and 10-bit H.264 are always read by the processor, and any file that fails this way is done again with the processor.
- **Score the picture quality.** Three short samples of the new video are compared with the original (VMAF). The rating (Excellent, Good, Fair or Take a look) and number appear on Waiting to Delete and History. It adds time to each conversion. HDR videos are not scored. It never deletes or blocks anything.

## Library health and savings

The **Health** tab lists unreadable files, videos with no sound, videos with none of the languages you keep (chosen in Settings), likely duplicate movies or episodes, and your video formats. The optional **Damage Check** reads every file in a folder or the whole library to find broken ones. It is slow (a large library can take weeks), waits while a conversion runs, can be paused or cancelled, and skips files already checked and unchanged. Nothing on this tab changes your library.

A library scan can be paused, resumed or cancelled. A later scan skips files already read.

**History** shows space saved and space still waiting to be freed, by show or movie and by month.

## Hide completed

Tick **Hide completed** beside **Folders** to hide folders and files that are already in the format chosen under **Convert to** (the green ones). A line shows how much is hidden, and **Select All** and **Start** leave hidden items alone. The choice is remembered on that device. It only changes what you see, and is not used with **Clean up tracks only**.

## New videos and Now Watching

Opening a folder reads the new and changed videos in it. Forge also checks the whole library every 15 minutes (switch it off under **Settings**, **Library and Hardware**). A file written in the last minute is left for the next check. Finding a video never converts it by itself: only you or your **Rules** do. If a library folder suddenly looks completely empty, the automatic check keeps its list; **Scan Library** updates it.

With a media server connected, **Now watching** at the top of the Library shows admins what is playing or paused (not who is watching), and those videos are marked **Being watched** for everyone. They can still be added to the queue: they keep their place and are converted after playback stops. Other files are converted meanwhile only with **Keep converting while something else is playing** switched on.

## Schedule, media servers and Compare

- **Schedule** (Settings): mark the hours of the week in which new conversions and damage checks may start, using your server's clock. A file already in progress is finished. Off by default.
- **Media Servers** (Settings): connect Jellyfin, Emby or Plex. No new conversion starts while something is playing or paused. Switch on **Keep converting while something else is playing** (off by default) to hold back only the file being watched or paused. If a server cannot be reached, conversions continue and the queue says so. Emby and Plex have not been tried on a real server.
- **A file being watched is not replaced**, with the switch on or off. If play starts during its conversion, Forge makes the new video and waits until you stop before replacing the old one. The queue waits behind it; **Cancel** keeps the original, and a restart converts it again.
- Forge recognises a file by its name and the name of its folder, so the media server may see the library under another path. If the server does not say which file is playing, Forge waits; if it plays another version of a title, the whole folder waits. **Test Connection** during playback shows whether the file is named. The buttons on **Waiting to Delete** and renaming earlier files do not check playback, and play pressed in the moment of the swap can still collide.
- Converting while you watch can make playback stutter on a small server, mostly when the media server is converting the video as it plays. Switch it off, or lower **CPU threads per job** in the container settings (that mainly affects processor conversions).
- **Compare** (Waiting to Delete): matching pictures from the original and new video with an on-picture slider or side by side, and 10-second clips side by side, muted until you turn the sound on. The temporary copies are removed when you close it. HDR colours are approximate.

## Rules

On the **Rules** tab, a rule matches new files by folder, size and current format and queues them with your chosen settings after a waiting period (7 days by default; a file that changes starts again). Forge scans for new files every hour while a rule is on. Only files first seen after the rule was made count, unless you include those already there. Each file is queued once: not again after a failure, removal or **Restore Original**. Rules stop adding files when the waiting folder's drive would have less than the free space you choose (50 GB by default), and never delete anything. A rule is off until you switch it on and save.

## Subtitles from Zilcho Subs

Connect [Zilcho Subs](https://github.com/Zilcho-Labs/zilcho-subs) 0.16 or later under **Settings** with its address and an API key made in its settings, and choose the languages to get. When a video has none of a chosen language inside or beside it, you can **convert now and add a subtitle file**, or **create the subtitles first and put them inside the video** (the separate files then go to the waiting folder). While waiting, other jobs carry on. If Zilcho Subs fails, cannot be reached or takes over 24 hours, the video is converted anyway with a warning. Zilcho Subs makes subtitles from the sound, so wording may contain mistakes.

## Try First

Select exactly one video and press **Try First**. Forge makes three 10-second samples (one
whole sample for videos under a minute) with the format, speed, quality, languages and sound
choices on the page. Compare them with the original, see the expected size of the whole file
and a picture score, then press **Convert With These Settings** or **Change Settings**.
A sample starts at once, even while a conversion runs or the schedule is closed. The
original is only read, and samples are removed when you close the screen. The expected size
is an estimate. It is not offered when the picture format is kept as it is.

## Notifications

In **Settings**, under **Notifications**, set up email (Google: use an app password) and add
people or services, each with the events they want. Other services use
[Apprise](https://github.com/caronc/apprise) addresses, for example `ntfy://your-topic` or
`discord://id/token`; texting usually needs a paid service. Email is only sent over an
encrypted connection. Passwords and service addresses are stored in the app's database and
never shown again. Finished and failed files are grouped; each problem is reported once.

## The size estimate

The savings shown are estimates from each video's data rate, adjusted by your own finished
conversions and samples made from 0.8 onward. Earlier conversions are not used. Folders show
a range that narrows as results build up.

## Queue and History

Select one or many queued items to move or remove them, or drag them into a new order. **Clear Queue** removes waiting, failed and cancelled items; the file being converted continues. Finished and removed items are listed on the **History** tab. **Waiting to Delete** is highlighted while old videos need your decision.

## Renaming

With **Rename converted files** on, a new video is named like `Movie.2013.1080p.BluRay.H265-ZilchoForge.mkv`, or `Show.S01E02.Title.720p.HDTV.H265-ZilchoForge.mkv` for an episode. The part after the hyphen is your **release group**, set under **Settings**, Names and Video Details. When Sonarr or Radarr know a file, its title, year, ID numbers and the group are also written inside the new video. A movie ID can be added to file names in Jellyfin/Emby or Plex style. **Rename Earlier Files** gives videos ending `.ZilchoLabs` the current group. The confirm box shows the new names first. If a title cannot be read safely, the name is not changed. Subtitle and information files with the same name are renamed too, nothing is ever overwritten, and **Restore Original** brings back the old names. Media servers may treat a renamed file as new.

## Sonarr and Radarr

On the **Settings** tab, enter each app's address (for example `192.168.1.10:8989`) and API key (in the app under Settings, General), save, and press **Test Connection**. Keys are stored in the App Data folder and are never shown again. Forge matches a file by its folder and file name. With the option ticked, monitoring is switched off when a conversion starts, so nothing downloads over it. If the conversion fails, is cancelled or is interrupted, your earlier setting comes back; pausing the queue changes nothing. After a success it stays off, and **Restore Original** puts your earlier setting back. Forge never switches on something that was off. If an app cannot be reached, Forge tries again every minute.

## Testing before you delete

After a conversion the new video stays in the right library folder. The **old video is moved to the "waiting to be deleted" folder**, which sits outside the folders your media server (Jellyfin, Plex) looks at, so nothing shows up twice. Open the **Waiting to Delete** tab to see everything that is waiting and how much space deleting it will free.

1. Play the new video in your own time.
2. Happy? Click **Delete the old video** (or tick several and use **Delete selected**). The old video is then permanently removed. Forge only ever deletes files it put in the waiting folder itself, and only when you click Delete.
3. The new one turned out bad? Click **Put the old video back**. The old video goes back to the library and the new one is removed.

Forge never deletes an old video while converting. The Waiting to Delete tab is the only place old videos are deleted.

**Always map the waiting folder to a real folder on your server** (`-v <waiting folder>:/review` in Docker, the "Waiting to Delete folder" path in the Unraid template). Without it, old videos land inside the container and are lost when the container is recreated. The image sets `REVIEW_REQUIRE_MOUNT=1`, so Forge refuses to hold videos in an unmapped folder.

Things to know:

- **Space is freed only after you click Delete.** The old videos stay in the waiting folder until then, so that folder must be on a drive with enough free space for them. The template default (`/mnt/user/forge-waiting-to-delete`) sits on your array: pick a drive or share with enough free space, and keep it outside your media folders.
- **Pick an empty folder** for the waiting folder. The first time Forge uses it, it adds one small hidden marker file there. If the folder later looks empty or different (for example the drive is not connected, or you changed the setting to another folder), Forge stops moving and deleting anything and the tab tells you why. If you chose the new folder on purpose, press **Reset Waiting Folder Check** and confirm. Nothing is deleted or moved, but every video that is waiting right now is set aside as "Missing" and cannot be deleted or put back from the app until the old folder is back. Files in the folder that Forge did not put there are never touched.
- **"Missing"** means the old video is not in the waiting folder right now (is the drive connected?). It comes back to Waiting by itself when its file is back in the folder it was moved to. If it is gone for good, **Remove from list** takes the line away; no files are touched.
- **"New video not found"**: if the new video is no longer where Forge left it (renamed, moved or replaced), Delete stops and says so. If you have checked the new video is safe, tick the box and use **Delete Anyway**. Put-back never has this override.
- **Fallback:** if no waiting folder is set up, or it cannot be written to, the old video is kept next to the new one as `.original`, as before.

## What the colours mean

- Grey: nothing in this folder is converted yet.
- Blue: some files are converted.
- Green: everything is converted.
- Yellow: waiting in the queue or converting right now.
- Red: something went wrong. Open it to read the plain-words reason.

## Safety promises

- The new file is checked before anything is replaced: right format, length and tracks, and the whole picture must play through cleanly.
- Your old video is moved to the waiting folder (or kept as `.original` if that folder is not ready) and is only deleted when you click Delete.
- If anything looks wrong, the original is left exactly as it was.
- If the original changes while converting, nothing is replaced.
- Leftover work files are cleaned up in the background on start (hidden folders and top-level `appdata`, `system`, `domains` and `isos` folders are skipped).
- The new file keeps the original's permissions (and owner, when run as root) so Jellyfin, Plex or Sonarr can still read it. Videos moved to the waiting folder and put back keep their owner too, where your server allows it.

## Upgrading to 0.9

Back up the App Data folder first: 0.8 cannot read the upgraded database. After upgrading,
create the super admin with the setup code (see **Signing in**).

## Upgrading to 0.8, 0.7, 0.6 or 0.5

Back up the App Data folder first: going back to an earlier version needs that backup.

## Upgrading from 0.1

The database is upgraded in place on first start. **Back up the App Data folder first:** after the upgrade, going back to 0.1 breaks library scans. Then press **Scan library** once so Forge can record each file's languages. Jobs still waiting from 0.1 run normally; if one had "delete the old video" ticked, the old video is now moved to the waiting folder instead.

## Hardware notes

- The CPU always works, but it is slow and warm.
- Hardware encoding needs `/dev/dri` passed in. Intel graphics can be used through QuickSync or VAAPI. The app tests the real hardware and only offers what actually works.
- AV1 on the CPU is offered only when this image's ffmpeg has the SVT-AV1 encoder, and it is very slow on small CPUs. Hardware AV1 is offered only where your graphics chip supports it (older Intel integrated graphics without hardware AV1 encoding will use the CPU or H.265 instead).
- Dolby Vision files are flagged. Dolby Vision's extra layer is dropped; the normal HDR picture stays when the file has one. Files in a Dolby Vision format with no regular HDR layer (profile 5) are refused and left alone, because the colours would come out wrong.
- HDR (10-bit) files keep their HDR information where possible.

## Licence

Zilcho Forge Media is free software licensed under the **GNU General Public License v3.0 or later (GPL-3.0-or-later)**; see `LICENSE`. Third-party components included in the container image (including FFmpeg, VMAF, x264, x265, SVT-AV1 and Intel Media Driver) keep their own licences and notices; see `THIRD_PARTY_NOTICES.md` and the **About & Licences** dialog in the app footer.

## Developers

Needs Python 3.11+ and ffmpeg on PATH. The Docker image builds one clean GPLv3 FFmpeg 8.1.3 from verified official source with VMAF scoring built in (`VMAF_FFMPEG` can still point to another ffmpeg if needed; without VMAF support, videos are simply not scored).

```
python -m venv .venv
pip install -e .[dev]
pytest
```

Run locally (it serves on port 8787):

Windows (PowerShell)
```
$env:CONFIG_DIR="C:\temp\forge-config"; $env:TEMP_DIR="C:\temp\forge-temp"; $env:LIBRARY_ROOTS="C:\temp\demo-library"
.venv\Scripts\python -m zilcho_forge
```

Linux
```
CONFIG_DIR=/tmp/forge-config TEMP_DIR=/tmp/forge-temp LIBRARY_ROOTS=/tmp/demo-library python -m zilcho_forge
```

`LIBRARY_ROOTS` can list several folders, separated by `;` on Windows and `:` on Linux. Other settings: `MAX_JOBS`, `THREADS` (per job; 0, the default, uses every available core), `PORT`, and `REVIEW_DIR` (the waiting folder; a full path outside your library, unset means old videos are kept as `.original`).

A small fake library for looking at the colours: `python tests/fixtures/make_demo_library.py <folder>`.

Docker:

```
docker build -t zilcho-forge:local .
docker run -d --name zilcho-forge -p 8787:8787 -v <appdata folder>:/config -v <temp folder>:/temp -v <library>:/media -v <waiting folder>:/review zilcho-forge:local
```

For a throwaway test run (nothing is kept afterwards), you can add `--rm` and leave out `-d --name zilcho-forge`.
