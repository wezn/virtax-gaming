# Stream checklist

Use this after [worker setup](setup.md#2-prepare-the-real-worker). Run commands as the studio owner, from the same directory and with the same state location throughout. Keep the operator terminal and creator browser off stream.

## Before chat joins

1. **Prepare the viewer site.** Follow [Invite remote viewers](setup.md#4-invite-remote-viewers). Proxy only the viewer listener. Replace the example origin below with your dedicated HTTPS site. Keep the studio port private.
2. **Start the studio.** From a checkout, run the following in a private terminal. These settings protect the shared point and submitted runs, and give a promoted viewer 30 seconds to accept a seat.

   ```sh
   ./ptm doctor --seats 3
   ./ptm run --recover --seats 3 --ready-seconds 30 \
     --viewer-port 7852 --viewer-url https://play.example.com
   ```

   With an [installed release](deploy.md), set the equivalent values in `studio.toml`, including `recover = true` and `ready_seconds = 30`. Use `./ptm start` from the installation directory or start the configured user service once.
3. **Check the site and storage.** Open the engine badge in the private studio. Check [free batch slots and disk space](operations.md#check-save-capacity). Once the studio is ready, open **Stream setup** and choose [Check viewer site](operations.md#check-the-viewer-site). Confirm the HTTPS check passes. From another terminal, use `./ptm health` and `./ptm check-viewer --require-https`. For OBS on another computer, [forward the private port](setup.md#3-stream-from-a-different-computer).
4. **Keep the links separate.** Open `./ptm link` privately. Choose **Stream setup → Set up OBS → Copy OBS link**. Put this private link in an OBS Browser Source at 1920 × 1080. You can also retrieve it with `./ptm wall`. Close extra previews and run `./ptm check-viewer --require-https --require-stream-view`. Confirm the picture in OBS. The studio counts connected previews as well as OBS sources. Use only the game grid or a selected review on stream.
5. **Prepare your position.** On a GPU worker, use [Save a start](setup.md#save-a-start-before-the-stream) to keep a tricky position before rehearsal. Restore it between rounds with **Saved runs → Use as source**. This changes the game on OBS.
6. **Try the handback.** Choose **Try as player**, move, send the run and choose **Back to studio → Take over my run**. Confirm OBS shows the game and hides the note. End this private round before inviting chat.
7. **Rehearse from outside the network.** On a phone over mobile data, open [the viewer connection test](operations.md#check-a-viewers-device) at `https://play.example.com/check` on your own viewer site. After it passes, run `./ptm pass` before opening a room. Use that one-use link on the phone. Make a move, send a run and take it over in the studio. Confirm OBS shows the game and hides the note. End the private round.

## Go live

1. Pin the URL from `./ptm lobby` in chat. Use [`./ptm lobby --keep`](setup.md#pin-one-link-for-the-stream) if the waiting link should survive studio restarts. Choose **Lobby → Show lobby QR** to put the waiting link on stream for two minutes. Choose **Share to lobby** when the current position is ready for chat. To inspect the copies before listing them, use **S**, keep the play link to yourself and choose **List this round** when ready. Repeat the listing decision for each new round.
2. Decide which returns to retain. **Keep run** saves a playable copy on the GPU worker. **Results** saves test data and private feedback. For busy rooms, `./ptm auto-results on` saves and clears every six returns and saves the last batch at close. Enable it in each room where you want it. Keep any playable copy **before** the batch fills.
3. Use `./ptm pause` to stop new arrivals and `./ptm resume` to reopen. If a link leaks, [replace the affected credentials](operations.md#replacing-credentials). A paused room still has a timer.
4. In manual mode, choose **Save and end** while the room is live to preserve outstanding reports. Between rounds, [stage a trusted build](setup.md#stage-a-build-while-streaming) and use **Results → Combine batches → Review suite → Run tests**. Open **Player reports** on a failure. Choose **Save report** for each build to [compare fixes in Test history](replay.md#compare-saved-reports).

## Stop or recover

- **Normal close.** End the room, run `./ptm close-lobby` and stop the studio with `./ptm stop`. Check `./ptm results` and `./ptm saved`. [Back up](backup.md) what you plan to keep.
- **Save failed.** Free space or repair the private results directory, then choose **Retry saving**. At expiry a failed automatic save ends viewer access and holds the unsaved reports. [Recovery steps](operations.md#when-results-cannot-be-saved) explain how to finish.
- **Interruption.** Use `./ptm suspend` to retain a protected room. After a crash follow [room recovery](setup.md#protect-a-room-during-an-interruption) with the same worker, port, state and build. Reopen the creator and OBS links, check the returns and resume joins. Replace the pinned link unless you kept it across restarts. Reopen the room to chat and list it when ready. Unsubmitted player progress is lost.
