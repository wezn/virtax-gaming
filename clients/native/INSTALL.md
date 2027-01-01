# Install the desktop app

An experimental app for games that run on someone else's computer. You need an
invitation to a Virtax Gaming library. The browser player works as before and
stays the recommended way to play.

![The library, with one paused game](images/library.webp)

*Pictures on this page show a simulated library with the project's own artwork.*

## What you need

- Ubuntu 24.04 on a 64-bit ARM computer. See [other systems](README.md#platforms).
- The `virtax-gaming-desktop` package file from the person who runs your library.
  There is no public download yet.
- A library with [desktop pairing](../../examples/launcher/ACCOUNTS.md#pair-a-desktop-app) turned on.
- Your invite link, or the library's web address if you have played there before.

## Install

Open a terminal in the folder with the file and run

```sh
sudo apt install ./virtax-gaming-desktop_*.deb
```

This is the only step that needs a terminal. Opening the file from the file
manager may work too, but nobody has tested that yet. Then open **Virtax Gaming**
from your apps.

## First visit

1. Paste your invite link or type the library's address.

   ![Entering the library's address](images/setup.webp)
2. Choose whether to stay signed in on this computer. This is off at first. It
   needs a system keyring such as GNOME Keyring. Without one, you sign in on each visit.

   ![Choosing how long to stay signed in](images/sign-in.webp)
3. Choose **Sign in with your browser**, then **Open the page**. Sign in there,
   open **Account** and type the code from the app under **Pair a desktop**. Check
   that the page shows the same code, then choose **Pair this desktop**. Never type
   a code that someone sent you. The app never sees your password.

   ![The code to type in the browser](images/approve.webp)
4. Choose a game. Only games that were shared with you appear.

## Play

| Control | Action |
| --- | --- |
| F12 or controller Back | Open the menu. Everything you hold is released |
| F11 | Full screen |
| F10 | Capture or free the mouse |
| F9 | Sound on or off |
| Escape, when the mouse is captured | Free the mouse |

Arrow keys, Tab, Enter and Escape work on every page. So do a mouse and a
controller: A chooses, B goes back and X shows more about a game.

![The menu over a running game](images/menu.webp)

**Pause and go to library**, or simply close the window. The game pauses and waits
for you. Next time, choose it again to continue where you stopped. To discard it,
press X or right-click the game and choose **End game**.

If the game is open on another screen, the app asks before it moves it here.

For 1080p at 120 pictures a second you need a display with at least that refresh
rate and a fast enough connection. **Settings** shows the rate that the app chose.

![Settings](images/settings.webp)

## When something goes wrong

| What you see | What to do |
| --- | --- |
| Reconnecting | Wait. The game is paused and safe. The app tries for about two minutes |
| The library restarted | Choose the game again |
| This library has no desktop sign-in | Ask its owner to turn on desktop pairing, or play in your browser |
| The code expired or was refused | Choose **Sign in with your browser** for a new code |
| You're asked to sign in again | The sign-in expired or this computer was removed. Sign in again |
| The picture stutters | Choose a lower **Picture quality** or **Frame rate** in Settings |
| The picture is corrupted | Set **Decoder** to CPU in Settings |
| Virtax Gaming is already open | Use the window that is open |

For a support request, run `virtax-gaming-desktop --check`. It lists the video
formats and drawing method that work here, and nothing personal.

## Sign out, update or remove

- **Switch accounts:** open **Account** in the app, choose **Sign out**, then sign
  in as someone else.
- **Lost computer:** open **Account** in your browser and remove the device.
- **Update:** install the newer file in the same way. You stay signed in.
- **Uninstall:** sign out in the app first, then run
  `sudo apt remove virtax-gaming-desktop`. Your settings stay in
  `~/.config/virtax-gaming-desktop`. Delete that folder to remove them too.

The app stores the library's address and your choices in that folder. If you chose
to stay signed in, your sign-in is in the system keyring. The app doesn't record
games, input or sound.
