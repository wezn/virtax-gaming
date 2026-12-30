"""Small capability gateway. The creator runs on loopback. A reverse proxy can expose just the viewer port."""

import asyncio
import contextlib
import itertools
import json
import logging
import re
import time

from aiohttp import WSMsgType, web
from prometheus_client import CONTENT_TYPE_LATEST

from . import cases, checks, ci, history, library, lobby, replay, results, sources, viewer
from .admission import Window
from .delivery import request_key
from .game import ROOT, delta_frame
from .room import Player, Refused, Studio, secret_equal

log = logging.getLogger(__name__)
WEB = ROOT / "web"
POLICY = (
    "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; "
    "img-src 'self' blob: data:; form-action 'none'; connect-src 'self'"
)


def bearer(req):
    scheme, _, value = req.headers.get("Authorization", "").partition(" ")
    if scheme != "Bearer" or not re.fullmatch(r"[A-Za-z0-9_-]{43}", value):
        raise Refused("This link is incomplete.", 401)
    return value


async def payload(request):
    if (
        request.content_type != "application/json"
        or request.headers.get("Content-Encoding", "identity") != "identity"
    ):
        raise Refused("JSON required.", 415)

    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("Duplicate JSON key")
        return obj

    def reject(_):
        raise ValueError("Invalid JSON value")

    try:
        async with asyncio.timeout(8):
            raw = await request.read()
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=reject)
    except TimeoutError as exc:
        raise Refused("Request timed out.", 408) from exc
    except (ValueError, RecursionError, UnicodeError) as e:
        raise Refused("Invalid JSON.", 400) from e
    if not isinstance(data, dict):
        raise Refused("Invalid request.", 400)
    return data


class Gateway:
    def __init__(
        self, studio: Studio, *, origins, viewer_only=False, viewer_url="", stop=None, metrics_key=None
    ):
        self.studio = studio
        self.ops = studio.ops
        self.metrics_key = metrics_key
        self.publish_key = None
        self.origins = origins
        self.viewer_only = viewer_only
        self.viewer_url = viewer_url
        self.stop = stop
        self.sockets = set()
        self.pending = 0
        # HTTP refreshes and the owner's live socket can arrive out of order.
        self.revisions = itertools.count(1)
        population = studio.limits.seats + studio.limits.queue
        self.handshake_limit = max(20, population)
        self.socket_limit = max(48, population * 3 + 8)
        self.arrivals = Window(max(50, population * 2), 10)
        self.viewer_checks = Window(3, 30)
        self.checking_viewer = False
        # Passive spectators must not consume a player's chance to enter.
        self.lobby_limits = {
            "poll": Window(500, 2),
            "poster": Window(100, 2),
            "enter": Window(max(100, population * 2), 2),
        }
        self.app = web.Application(
            middlewares=[self.guard],
            client_max_size=4096,
            handler_args={
                "auto_decompress": False,
                "keepalive_timeout": 30,
                "max_headers": 64,
                "read_bufsize": 16384,
            },
        )
        self.app.on_response_prepare.append(self.headers)
        self.app.on_shutdown.append(self.shutdown)
        routes = [
            web.get("/", self.index),
            web.get("/play", self.index),
            web.get("/health", self.health),
            web.get("/ready", self.ready),
            web.post("/api/join", self.join),
            web.post("/api/action", self.action),
            web.get("/api/state", self.state),
            web.get("/api/live", self.live),
        ]
        if not self.studio.archived:
            routes.extend(
                [
                    web.get("/check", self.device_check),
                    web.get("/lobby", self.index),
                    web.get("/api/lobby", self.lobby),
                    web.get("/api/lobby/poster/{id}", self.poster),
                    web.post("/api/lobby/enter", self.enter),
                ]
            )
        if not viewer_only:
            routes.extend(
                [
                    web.get("/studio", self.index),
                    web.get("/api/case/{id}", self.case),
                    web.get("/api/replay/{id}", self.replay),
                    web.get("/api/library", self.catalogue),
                    web.get("/api/library/{id}/{which}/preview", self.preview),
                    web.get("/api/results", self.results),
                    web.get("/api/feedback", self.feedback_index),
                    web.get("/api/results/{key}", self.results),
                    web.get("/api/results/{key}/reports/{number}", self.result_feedback),
                    web.get("/api/results/{key}/tests/{number}", self.individual_test),
                    web.get("/api/results/{key}/download", self.download_results),
                    web.get("/api/checks/{key}/junit", self.download_junit),
                    web.get("/api/history", self.saved_checks),
                    web.get("/api/history/{key}", self.saved_checks),
                    web.get("/api/history/{key}/junit", self.saved_junit),
                    web.get("/api/ops", self.summary),
                    web.post("/api/check-viewer", self.check_viewer),
                    web.get("/metrics", self.metrics),
                    web.post("/api/stop", self.halt),
                    web.post("/api/suspend", self.halt),
                    web.post("/api/rekey", self.rekey),
                ]
            )
            if not self.studio.archived:
                routes.extend([web.get("/wall", self.index), web.get("/api/wall", self.live)])
        for path in WEB.rglob("*"):
            if path.is_file() and path.suffix in {".js", ".woff2", ".css", ".svg", ".png", ".webp", ".jpg"}:
                routes.append(web.get("/" + path.relative_to(WEB).as_posix(), self.asset))
        self.app.add_routes(routes)

    async def headers(self, _, response):
        self.ops.requests.labels(
            "viewer" if self.viewer_only else "local", f"{response.status // 100}xx"
        ).inc()
        response.headers["Content-Security-Policy"] = POLICY
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = "no-store"

    @web.middleware
    async def guard(self, request, handler):
        try:
            if any(
                len(request.headers.getall(name, ())) > 1
                for name in (
                    "Host",
                    "Origin",
                    "Authorization",
                    "Idempotency-Key",
                    "Content-Type",
                    "Content-Encoding",
                    "X-PTM-Client-IP",
                )
            ):
                raise Refused("Repeated request header.", 400)
            origin = request.headers.get("Origin")
            if not any(o.partition("://")[2] == request.host for o in self.origins):
                raise Refused("Use the configured playtest host.", 403)
            if origin is not None and origin not in self.origins:
                raise Refused("Unexpected origin.", 403)
            if self.ops.draining and request.path not in ("/health", "/ready", "/api/ops", "/metrics"):
                raise Refused("The studio is shutting down.", 503)
            return await handler(request)
        except Refused as err:
            headers = {"Retry-After": str(err.retry_after)} if err.retry_after else None
            return web.json_response({"error": str(err)}, status=err.status, headers=headers)
        except library.StorageFull:
            return web.json_response(
                {"error": "The studio needs more disk space. Try again later."}, status=507
            )
        except web.HTTPException:
            raise
        except Exception:
            log.exception("Failed %s", request.method)
            return web.json_response(
                {"error": "The game worker could not finish this request. Check the studio log."},
                status=503,
            )

    async def health(self, _):
        return web.json_response({"status": "alive"}, headers={viewer.INSTANCE: self.studio.instance})

    async def ready(self, _):
        ok = not self.ops.reason
        return web.json_response({"ready": ok}, status=200 if ok else 503)

    async def summary(self, req):
        if self.auth(bearer(req)) is not None:
            raise Refused("Creator access required.", 403)
        return web.json_response(self.ops.summary())

    async def check_viewer(self, req):
        token = bearer(req)
        if not secret_equal(token, self.studio.secret):
            raise Refused("Creator access required.", 403)
        if req.query_string or await payload(req):
            raise Refused("Use the configured viewer site.", 400)
        if self.ops.draining or not secret_equal(token, self.studio.secret):
            raise Refused("Studio access changed.", 403)
        if self.checking_viewer:
            raise Refused("A viewer site check is already running.")
        self.viewer_checks.check()
        self.checking_viewer = True
        try:
            report = await viewer.check(self.viewer_url, self.studio.instance)
        except viewer.ViewerProblem as exc:
            raise Refused(str(exc), 422) from exc
        except (ValueError, OSError) as exc:
            raise Refused("Check the viewer address and local certificate trust.", 422) from exc
        finally:
            self.checking_viewer = False
        self.auth(token)
        return web.json_response(report | {"stream_views": len(self.ops.stream_views)})

    async def metrics(self, req):
        token = bearer(req)
        if not secret_equal(token, self.metrics_key) and not secret_equal(token, self.studio.secret):
            raise Refused("Monitoring access required.", 403)
        return web.Response(body=self.ops.prometheus(), headers={"Content-Type": CONTENT_TYPE_LATEST})

    async def index(self, _):
        return web.FileResponse(WEB / "index.html")

    async def device_check(self, _):
        return web.FileResponse(WEB / "check.html")

    async def asset(self, req):
        # Static resources are enumerated at startup. Never use a request path to open a file.
        return web.FileResponse(WEB / req.match_info.route.resource.canonical.lstrip("/"))

    def auth(self, ticket):
        player = self.studio.authorize(ticket)
        if self.viewer_only and player is None:
            raise Refused("Only players can connect here.", 403)
        if player:
            player.claimed = True
        return player

    def lobby_request(self, req, kind):
        if self.ops.draining:
            raise Refused("The studio is shutting down.", 503)
        room = lobby.current(self.studio, bearer(req))
        try:
            self.lobby_limits[kind].check()
        except Refused:
            self.ops.lobby_requests.labels(kind, "limited").inc()
            raise
        self.ops.lobby_requests.labels(kind, "allowed").inc()
        return room

    async def lobby(self, req):
        room = self.lobby_request(req, "poll")
        return web.json_response(lobby.view(room) | {"server_time": round(time.time() * 1000)})

    async def poster(self, req):
        room = lobby.listing(self.lobby_request(req, "poster"), req.match_info["id"])
        return web.Response(body=room.point.first.jpeg, content_type="image/jpeg")

    async def enter(self, req):
        data = await payload(req)
        room = self.lobby_request(req, "enter")
        return web.json_response(lobby.enter(room, data.get("id")))

    async def join(self, req):
        try:
            return await self.admit(req)
        except Refused as err:
            self.ops.joins.labels("limited" if err.status == 429 else "refused").inc()
            raise

    async def admit(self, req):
        token = bearer(req)
        body = await payload(req)
        if self.ops.draining:
            raise Refused("The studio is shutting down.", 503)
        r = self.studio.room
        if r is None:
            raise Refused("This playtest has ended.", 410)
        # Only the dedicated loopback proxy is trusted to replace this
        # header. The local studio doesn't need a proxy to test new seats.
        address = req.headers.get("X-PTM-Client-IP", "") if self.viewer_only else None
        before = r.count
        p = r.admit(
            token,
            body.get("resume"),
            address=address,
            budget=self.arrivals,
            join_id=request_key(body.get("join_id")),
        )
        self.ops.joins.labels("new" if r.count != before else "resume").inc()
        return web.json_response({"ticket": p.ticket, "name": p.name})

    async def action(self, req):
        token = bearer(req)
        p = self.auth(token)
        if p:
            p.actions.check()
        data = await payload(req)
        # Reading the body yields. A stop request may have closed admission
        # since the middleware checked, before this command became pending.
        if self.ops.draining:
            raise Refused("The studio is shutting down.", 503)
        self.auth(token)
        key = request_key(req.headers.get("Idempotency-Key"))
        receipts = (p or self.studio).receipts
        start = time.monotonic()
        status = "failed"
        try:
            result = await receipts.apply(key, self.studio.command, token, data)
            status = "ok"
        except Refused:
            status = "refused"
            raise
        finally:
            self.ops.action("player" if p else "creator", data.get("op"), status, time.monotonic() - start)
        if p:
            p.seen = time.monotonic()
        return web.json_response({"ok": True} | (result or {}))

    def snapshot(self, p):
        data, frames = self.studio.view(p)
        if p is None:
            data["viewer_url"] = self.viewer_url
            if not self.studio.archived:
                data["wall_key"] = self.studio.wall_key
                data["stream_views"] = len(self.ops.stream_views)
                data["lobby"] = lobby.creator(self.studio)
        return data, frames

    async def state(self, req):
        p = self.auth(bearer(req))
        if p:
            p.reads.check()
        data = self.snapshot(p)[0]
        if p is None:
            data["revision"] = next(self.revisions)
        return web.json_response(data)

    async def case(self, req):
        if self.auth(bearer(req)) is not None:
            raise Refused("Creator access required.", 403)
        studio = self.studio.saved_session or self.studio
        report = studio.find(req.match_info["id"])
        custom = studio.bundle
        export = cases.trace if custom else cases.export
        case = export(studio.room.point, report.point)
        filename = "inputs" if custom else "neon-quay"
        return web.json_response(
            case, headers={"Content-Disposition": f'attachment; filename="{filename}-{report.id}.json"'}
        )

    async def replay(self, req):
        if self.auth(bearer(req)) is not None:
            raise Refused("Creator access required.", 403)
        studio = self.studio.saved_session or self.studio
        report = studio.find(req.match_info["id"])
        if not studio.bundle or not studio.bundle.replay:
            raise Refused("This game does not support portable replay.", 409)
        result = replay.export(studio.bundle, studio.room.point, report.point)
        return web.json_response(
            result, headers={"Content-Disposition": f'attachment; filename="replay-{report.id}.json"'}
        )

    async def catalogue(self, req):
        token = bearer(req)
        if self.auth(token) is not None or not self.studio.engine.hardware or self.studio.archived:
            raise Refused("A GPU studio is required to manage saved runs.", 403)
        pack = self.studio.bundle
        build = self.studio.source.build if self.studio.source else None
        data = await asyncio.to_thread(library.catalogue, lambda saved: sources.choices(saved, pack, build))
        self.auth(token)  # The operator may have replaced the creator key during the read.
        if self.studio.room:
            saved = {r["id"]: r["bytes"] for r in data["runs"]}
            for report in self.studio.room.reports.values():
                report.kept = saved.get(report.id, 0)
            self.studio.notify()
        return web.json_response(data)

    async def preview(self, req):
        token = bearer(req)
        if self.auth(token) is not None or not self.studio.engine.hardware or self.studio.archived:
            raise Refused("A GPU studio is required to preview a saved game.", 403)
        try:
            frame = await asyncio.to_thread(library.preview, req.match_info["id"], req.match_info["which"])
        except (ValueError, OSError) as exc:
            raise Refused("Could not load the saved picture.", 404) from exc
        self.auth(token)
        return web.Response(body=frame, content_type="image/jpeg")

    async def rekey(self, req):
        token = bearer(req)
        data = await payload(req)
        if self.ops.draining:
            raise Refused("The studio is shutting down.", 503)
        if self.auth(token) is not None or not self.publish_key:
            raise Refused("Local creator access required.", 403)
        self.studio.rekey(data.get("scope"), self.publish_key)
        # Never send replacement credentials to the retiring browser.
        return web.json_response({"ok": True})

    async def feedback_index(self, req):
        token = bearer(req)
        if not secret_equal(token, self.studio.secret) or self.studio.archived:
            raise Refused("Local creator access required.", 403)
        if req.query_string:
            raise Refused("Filter private reports in the studio.", 400)
        index = await asyncio.to_thread(results.feedback_index)
        self.auth(token)
        return web.json_response(index)

    async def saved_results(self, req):
        token = bearer(req)
        if self.auth(token) is not None or self.studio.archived:
            raise Refused("Local creator access required.", 403)
        key = req.match_info.get("key")
        try:
            value = (
                await asyncio.to_thread(results.selection, key)
                if key
                else await asyncio.to_thread(results.catalogue)
            )
        except (ValueError, OSError) as exc:
            raise Refused("This result set is missing or damaged.", 404) from exc
        self.auth(token)
        return value

    async def results(self, req):
        data = await self.saved_results(req)
        if "key" not in req.match_info:
            return web.json_response(data)
        return web.json_response(
            results.view(data, detail=True) | {"builds": checks.choices(self.studio, data)}
        )

    async def result_feedback(self, req):
        data = await self.saved_results(req)
        number = req.match_info["number"]
        if not re.fullmatch("[1-9][0-9]?", number):
            raise Refused("No saved test with this number.", 404)
        return web.json_response(results.feedback(data, int(number)))

    async def individual_test(self, req):
        data = await self.saved_results(req)
        number = req.match_info["number"]
        if not re.fullmatch("[1-9][0-9]?", number):
            raise Refused("No saved test with this number.", 404)
        raw = results.one_fixture(data, int(number))
        return web.Response(
            body=raw,
            content_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="case-{int(number):02}.json"'},
        )

    async def download_junit(self, req):
        if self.auth(bearer(req)) is not None or self.studio.archived:
            raise Refused("Local creator access required.", 403)
        key = req.match_info["key"]
        return self.junit_file(key, checks.junit(self.studio, key))

    async def history_data(self, req, *, download=False):
        token = bearer(req)
        if self.auth(token) is not None or self.studio.archived:
            raise Refused("Local creator access required.", 403)
        key = req.match_info.get("key")
        try:
            if download:
                data = await asyncio.to_thread(history.read, key)
            elif key:
                data = await asyncio.to_thread(history.detail, key, req.query.get("compare"))
            else:
                data = await asyncio.to_thread(history.catalogue)
        except (ValueError, OSError) as exc:
            raise Refused("This test report is missing or damaged.", 404) from exc
        self.auth(token)
        return data

    async def saved_checks(self, req):
        return web.json_response(await self.history_data(req))

    async def saved_junit(self, req):
        report = await self.history_data(req, download=True)
        return self.junit_file(report["id"], ci.junit_bytes(report))

    @staticmethod
    def junit_file(key, content):
        return web.Response(
            body=content,
            content_type="application/xml",
            headers={"Content-Disposition": f'attachment; filename="playtest-check-{key}.xml"'},
        )

    async def download_results(self, req):
        data = await self.saved_results(req)
        key = (
            results.identity(data["selection"])
            if data["format"] == results.SUITE
            else req.match_info["key"]
        )
        return web.Response(
            body=results.archive(data),
            content_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="playtest-{key}.zip"'},
        )

    async def halt(self, req):
        token = bearer(req)
        if self.auth(token) is not None or self.stop is None:
            raise Refused("Creator access required.", 403)
        room = self.studio.room
        review = self.studio.saved_session
        # Includes in-progress game swaps, archive writes, test suites and
        # operations in a private saved review. New commands inherit this guard.
        if (room and room.pending) or self.studio.busy or (review and review.busy):
            raise Refused("Wait for the current playtest operation to finish before shutting down.")
        if req.path == "/api/suspend":
            if not self.studio.journal or not room or not (room.active or room.collection.final_recorded):
                raise Refused("Suspending requires a protected room started with --recover.")
        else:
            if room and not room.closed and (room.collection.enabled or room.collection.holding):
                await self.studio.command(token, {"op": "end", "room": room.access.id})
                self.auth(token)
            self.studio.discard_on_exit = True
        self.ops.draining = True
        asyncio.get_running_loop().call_later(0.1, self.stop.set)
        return web.json_response({"ok": True})

    async def push(self, ws, ticket, event, wall, *, lossless=False, webp=False, pan=False):
        fingerprints = {}
        # Each channel has a reference hash. Only a connection that missed a
        # turn's start needs to keep the pixels of its own full opening too.
        bases = {}
        previous = ""
        while not ws.closed:
            await event.wait()
            event.clear()
            try:
                if wall:
                    if not secret_equal(ticket, self.studio.wall_key):
                        raise Refused("Stream link expired.", 410)
                    data, frames = self.studio.wall()
                else:
                    data, frames = self.snapshot(self.auth(ticket))
            except Refused:
                async with asyncio.timeout(12):
                    await ws.send_json({"ended": True})
                return
            content = json.dumps(data, separators=(",", ":"))
            keys = {n: (f.sha, lossless and bool(f.lossless)) for n, f in frames.items() if f}
            changes = [n for n, key in keys.items() if key != fingerprints.get(n)]
            # One writer per browser. A slow client picks up the newest frame
            # after its write completes. It can never stall a VM or other clients.
            async with asyncio.timeout(12):
                if content != previous or changes:
                    if data["role"] == "creator":
                        data["revision"] = next(self.revisions)
                    regions = {}
                    images = {}
                    for n in changes:
                        frame = frames[n]
                        if not lossless or not frame.lossless:
                            images[n] = (
                                await asyncio.to_thread(lambda frame=frame: frame.jpeg)
                                if frame.region
                                else frame.jpeg
                            )
                            bases.pop(n, None)
                            continue
                        area = frame.region
                        reference, opening = bases.get(n, (None, None))
                        if (
                            opening
                            and area
                            and area.base == opening.base
                            and area.base != reference
                            and (area.base, True) != fingerprints.get(n)
                        ):
                            # This socket opened partway into the same move.
                            # Compare against the full picture it received once,
                            # never a possibly skipped pose or a private earlier view.
                            frame = await asyncio.to_thread(
                                delta_frame, area.full, frame.sha, (reference, opening.full)
                            )
                            area = frame.region
                        if (
                            area
                            and (not area.pan or pan)
                            and (area.base == reference or (area.base, True) == fingerprints.get(n))
                        ):
                            # Promote the last packet only when the next crop
                            # names it as the verified base. A landing sampled
                            # before the guest reply never needs sending twice.
                            regions[n] = {
                                "x": area.x,
                                "y": area.y,
                                "scale": area.scale,
                                "previous": area.base != reference,
                            }
                            if area.pan:
                                regions[n]["pan"] = area.pan
                            if area.gap:
                                regions[n]["gap"] = area.gap
                            images[n] = (
                                await asyncio.to_thread(lambda frame=frame: frame.png_patch)
                                if not webp and frame.lossless.startswith(b"RIFF")
                                else frame.lossless
                            )
                            if area.base != reference:
                                bases[n] = (area.base, None)
                        else:
                            # A reconnect or a scene cut can land halfway through
                            # a move. Never apply a crop to an unrelated picture.
                            images[n] = (
                                await asyncio.to_thread(lambda frame=frame: frame.complete.lossless)
                                if area
                                else frame.lossless
                            )
                            bases[n] = (frame.sha, area if pan else None)
                    message = data | {"server_time": round(time.time() * 1000), "updates": changes}
                    if regions:
                        message["regions"] = regions
                    await ws.send_json(message)
                    previous = content
                    for channel, image in images.items():
                        await ws.send_bytes(bytes([channel]) + image)
                        self.ops.frames.labels(data["role"]).inc()
                        self.ops.sent.labels(data["role"]).inc(len(image))
                fingerprints = keys
                bases = {n: base for n, base in bases.items() if n in keys}
                # A socket is useful only after the first complete picture.
                # Rotation can interrupt a write. Never count a retired key.
                if (
                    wall
                    and changes
                    and event not in self.ops.stream_views
                    and secret_equal(ticket, self.studio.wall_key)
                ):
                    self.ops.stream_views.add(event)
                    self.studio.notify()

    async def live(self, req):
        if self.pending >= self.handshake_limit or len(self.sockets) >= self.socket_limit:
            raise Refused("Connection limit reached.", 429, retry_after=3)
        ws = web.WebSocketResponse(heartbeat=18, compress=False, max_msg_size=1024, timeout=3)
        # Reserve before the first await. Count unauthenticated handshakes
        # separately so slow connections cannot take every active slot.
        self.pending += 1
        self.sockets.add(ws)
        opening = True
        event = asyncio.Event()
        player: Player | None = None
        registered = False
        try:
            await ws.prepare(req)
            if self.ops.draining:
                return ws
            # The ticket is only in this opening message, never in logs or query strings.
            msg = await ws.receive(timeout=6)
            if self.ops.draining or msg.type != WSMsgType.TEXT:
                return ws
            ticket = msg.data
            wall = req.path == "/api/wall"
            if wall:
                if not secret_equal(ticket, self.studio.wall_key):
                    raise Refused("Stream key required.", 403)
            else:
                player = self.auth(ticket)
            if player:
                if player.sockets >= 3:
                    raise Refused("Too many connections to this seat.", 429)
                player.sockets += 1
                registered = True
                self.studio.notify()
            self.pending -= 1
            opening = False
            self.studio.events.add(event)
            event.set()

            async def reader():
                async for _ in ws:
                    # The socket is deliberately read-only after authentication.
                    break

            tasks = [
                asyncio.create_task(
                    self.push(
                        ws,
                        ticket,
                        event,
                        wall,
                        lossless=req.query.get("frames") == "png",
                        webp=req.query.get("webp") == "1",
                        pan=req.query.get("pan") == "1",
                    )
                ),
                asyncio.create_task(reader()),
            ]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        except Refused as err:
            with contextlib.suppress(ConnectionError):
                await ws.send_json({"retry": True} if err.status == 429 else {"ended": True})
        except (TimeoutError, ConnectionError):
            pass
        finally:
            if opening:
                self.pending -= 1
            if registered:
                player.sockets -= 1
                player.seen = time.monotonic()
                self.studio.notify()
            self.studio.events.discard(event)
            if event in self.ops.stream_views:
                self.ops.stream_views.remove(event)
                self.studio.notify()
            self.sockets.discard(ws)
            if ws.prepared:
                await ws.close()
        return ws

    async def shutdown(self, _):
        await asyncio.gather(
            *(ws.close(code=1001, message=b"Server stopping") for ws in list(self.sockets) if ws.prepared),
            return_exceptions=True,
        )
