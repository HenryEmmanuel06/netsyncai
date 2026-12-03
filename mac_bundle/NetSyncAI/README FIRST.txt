NetSync AI — macOS agent
=========================

SETUP (one minute)
1. Move this folder somewhere permanent — e.g. ~/Applications or your Desktop.
2. Right-click "NetSync Agent.command" → Open → Open (Gatekeeper asks once;
   the app isn't signed yet).
3. First run unpacks the bundled Python and installs components — needs
   internet once, then the NetSync window opens.
4. In the app: Pair with the 8-char code from the web dashboard → choose
   folders to share → it stays connected while the window runs.


IF DOUBLE-CLICK SHOWS "could not be executed because you do not have
appropriate access privileges"
--------------------------------------------------------------------
The executable bit was stripped in transit — typically when the zip was
unpacked by a non-Apple tool or delivered through a messaging app
(WhatsApp, Slack) that re-archives files.

Easiest fixes, pick ONE:

  A) Preferred — re-download the .DMG version from the download page.
     A disk image mounts as a real filesystem, so permissions always
     survive.

  B) Terminal (30 seconds):
       cd "path/to/this folder"
       chmod +x "NetSync Agent.command"
     then right-click → Open as above.


Apple Silicon (M1/M2/M3/M4) and Intel both work — the bundle picks the
right bundled Python automatically.
