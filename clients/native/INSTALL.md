# Install the desktop app

An experimental app for games that run on someone else's computer. You need an
invitation to a Virtax Gaming library. The browser player works as before and
stays the recommended way to play.

![The library, with one paused game](images/library.webp)

*Pictures on this page show a simulated library with the project's own artwork.*

## What you need

- Ubuntu 24.04, Windows or a Mac. See [what was tested on each](README.md#platforms).
- The package file for your system from the person who runs your library. There is
  no public download yet.

  | System | File |
  | --- | --- |
  | Ubuntu 24.04 on an ARM processor | `virtax-gaming-desktop_VERSION_arm64.deb` |
  | Ubuntu 24.04 on an Intel or AMD processor | `virtax-gaming-desktop_VERSION_amd64.deb` |
  | Windows on an Intel or AMD processor | `virtax-gaming-VERSION-windows-x64-setup.exe` |
  | Mac with Apple silicon | `virtax-gaming-VERSION-macos-arm64.dmg` |
  | Mac with an Intel processor | `virtax-gaming-VERSION-macos-x86_64.dmg` |
- A library with [desktop pairing](../../examples/launcher/ACCOUNTS.md#pair-a-desktop-app) turned on.
- Your invite link, or the library's web address if you have played there before.

## Install

The packages don't have a developer signature yet, so Windows and macOS warn you
before the first start. Only continue with a file that came straight from someone
you trust.

### Ubuntu

1. Double-click the file and choose **Install**. If another program opens, right-click
   the file, choose **Open With** and pick **App Center** or **Software**.
2. Type your password. Ubuntu may say that the file comes from outside its store.
3. Open **Virtax Gaming** from your apps.

If neither program can open the file, run this in its folder instead.

```sh
sudo apt install ./virtax-gaming-desktop_*.deb
```

### Windows

1. Open the setup file. If Windows says that it protected your PC, choose **More
   info**, then **Run anyway**.
2. Choose **Finish**. Later, open **Virtax Gaming** from the Start menu.

It installs for your user only and needs no administrator.

![The app in a Windows window](images/windows.webp)

### Mac

1. Open the disk image and drag **Virtax Gaming** to **Applications**.
2. Open it from **Applications**. macOS refuses the first time. Close that message,
   open **System Settings**, then **Privacy & Security**, and choose **Open Anyway**.

![The app in a Mac window](images/macos.webp)

## First visit

1. Paste your invite link or type the library's address.

   ![Entering the library's address](images/setup.webp)
2. Choose whether to stay signed in on this computer. This is off at first. It
   uses GNOME Keyring or a similar keyring on Ubuntu, Credential Manager on Windows
   and the keychain on a Mac. Without one, you sign in on each visit.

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

For a support request on Ubuntu, run `virtax-gaming-desktop --check`. On a Mac, run
`"/Applications/Virtax Gaming.app/Contents/MacOS/Virtax Gaming" --check`. It lists
the video formats and drawing method that work here, and nothing personal.

## Sign out, update or remove

- **Switch accounts:** open **Account** in the app, choose **Sign out**, then sign
  in as someone else.
- **Lost computer:** open **Account** in your browser and remove the device.
- **Update:** close the app and install the newer file in the same way. You stay
  signed in on Ubuntu and Windows. A Mac asks you to sign in once more, because
  these packages have no developer signature. Your paused games are safe. You can
  remove the older entry for that Mac under **Account** in your browser.
- **Uninstall:** sign out in the app first. Your settings stay until you delete
  their folder.

  | System | Remove the app | Settings folder |
  | --- | --- | --- |
  | Ubuntu | The bin button in **Software**, or `sudo apt remove virtax-gaming-desktop` | `~/.config/virtax-gaming-desktop` |
  | Windows | **Settings**, **Apps**, **Installed apps** | `%APPDATA%\Virtax Gaming` |
  | Mac | Move it from **Applications** to the Trash | `~/Library/Application Support/Virtax Gaming` |

The app stores the library's address and your choices in that folder. If you chose
to stay signed in, your sign-in is in the system's credential store. The app doesn't record
games, input or sound.
