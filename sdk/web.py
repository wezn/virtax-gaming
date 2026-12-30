"""Run a trusted offline HTML5 build on the game's private Linux display."""

import argparse
import mimetypes
import os
import sys
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

ORIGIN = "ptm://game/"
POLICY = (
    "default-src 'self' data: blob:; connect-src 'self' data: blob:; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval' blob:; style-src 'self' 'unsafe-inline'; "
    "object-src 'none'; frame-src 'none'; form-action 'none'; base-uri 'self'"
)
# The standard Godot 4 shell finishes loading the document before it compiles
# the engine. Only expose a window to the adapter once the shell retires its
# status overlay. The adapter also bounds the wait if the loader stalls.
GODOT_READY = """
return new Promise(resolve => {
    const observer = new MutationObserver(check);
    function check() {
        const overlay = document.getElementById("status");
        const error = document.getElementById("status-notice")?.textContent;
        if (!overlay || error) {
            observer.disconnect();
            resolve(!error);
        }
    }
    observer.observe(document.documentElement, {childList: true, subtree: true});
    check();
});
"""


def asset(root, url):
    """Resolve only this build's files. There is no HTTP listener or file:// access."""
    if not url.startswith(ORIGIN):
        return None
    try:
        relative = Path(unquote(urlsplit(url).path[1:], errors="strict"))
        if relative.is_absolute() or any(p.startswith(".") for p in relative.parts):
            return None
        path = (root / relative).resolve()
        if path.is_relative_to(root) and path.is_file():
            return path
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def entry_uri(entry):
    # Encode literal #, ? and % in the trusted filename, leaving relative URLs
    # in the document to resolve against the page's actual subdirectory.
    return ORIGIN + quote(Path(entry).as_posix())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--entry", default="index.html")
    parser.add_argument("--webgl", action="store_true")
    parser.add_argument("--godot4", action="store_true")
    args = parser.parse_args()
    webgl = args.webgl
    if webgl:
        # WebKit needs its own driver choice. Keep software preview on the CPU
        # and leave Xvfb and the adapter's presentation context untouched.
        os.environ.pop("GALLIUM_DRIVER", None)
        if os.environ.get("PTM_VIRGL") == "1":
            os.environ.pop("LIBGL_ALWAYS_SOFTWARE", None)
    import gi

    gi.require_version("WebKit2", "4.1")
    gi.require_version("Gtk", "3.0")
    gi.require_version("Soup", "3.0")
    from gi.repository import Gio, GLib, Gtk, Soup, WebKit2

    root = Path.cwd()

    def serve(request, *_):
        path = asset(root, request.get_uri())
        # Keep large Wasm modules and game packs out of Python and avoid a
        # second full copy in GLib. WebKit reads each file as a stream.
        stream, size = Gio.MemoryInputStream.new(), 0
        if path:
            try:
                size = path.stat().st_size
                stream = Gio.File.new_for_path(str(path)).read()
            except (GLib.Error, OSError):
                path, size = None, 0
        mime = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        response = WebKit2.URISchemeResponse.new(stream, size)
        response.set_status(200 if path else 404, None)
        response.set_content_type(mime)
        headers = Soup.MessageHeaders.new(Soup.MessageHeadersType.RESPONSE)
        # Fetch exposes the HTTP headers separately from WebKit's resource
        # type. WebAssembly.instantiateStreaming checks the actual header.
        headers.append("Content-Type", mime)
        headers.append("Content-Security-Policy", POLICY)
        response.set_http_headers(headers)
        request.finish_with_response(response)

    context = WebKit2.WebContext.new_ephemeral()
    context.register_uri_scheme("ptm", serve, None)
    manager = context.get_security_manager()
    manager.register_uri_scheme_as_secure("ptm")
    manager.register_uri_scheme_as_cors_enabled("ptm")
    view = WebKit2.WebView.new_with_context(context)
    view.set_is_muted(True)
    settings = view.get_settings()
    policy = WebKit2.HardwareAccelerationPolicy
    settings.set_hardware_acceleration_policy(policy.ON_DEMAND if webgl else policy.NEVER)
    settings.set_enable_webgl(webgl)
    settings.set_enable_media_stream(False)
    settings.set_allow_file_access_from_file_urls(False)
    settings.set_allow_universal_access_from_file_urls(False)
    window = Gtk.Window()
    window.set_decorated(False)
    window.set_default_size(1280, 720)
    window.add(view)

    def navigate(_, decision, kind):
        if kind == WebKit2.PolicyDecisionType.RESPONSE:
            return False
        action = decision.get_navigation_action()
        url = action.get_request().get_uri()
        if kind == WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION or not url.startswith(ORIGIN):
            decision.ignore()
            return True
        return False

    def show():
        window.show_all()
        view.grab_focus()

    def godot_loaded(view, result, *_):
        try:
            ok = view.call_async_javascript_function_finish(result).to_boolean()
        except GLib.Error:
            ok = False
        if ok:
            show()
        else:
            print("Godot web startup failed", file=sys.stderr)
            Gtk.main_quit()

    def loaded(_, event):
        if event != WebKit2.LoadEvent.FINISHED:
            return
        if args.godot4:
            view.call_async_javascript_function(GODOT_READY, -1, None, "ptm", None, None, godot_loaded)
        else:
            show()

    def terminated(_, reason):
        print("HTML5 game process stopped", reason, file=sys.stderr)
        Gtk.main_quit()

    view.connect("decide-policy", navigate)
    view.connect("load-changed", loaded)
    view.connect("web-process-terminated", terminated)
    window.connect("destroy", Gtk.main_quit)
    view.load_uri(entry_uri(args.entry))
    Gtk.main()


if __name__ == "__main__":
    main()
