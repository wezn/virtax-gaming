"""Launch credentials are deliberately absent from the command line."""

import getpass
import os
import sys
import warnings

from yarl import URL

from .access import COOKIE, Access, Refused


def private_line(prompt, *, stdin=False):
    if stdin:
        if sys.stdin.isatty():
            raise Refused("Redirect a private file or pipe to standard input.")
        line = sys.stdin.readline(1025)
    else:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                line = getpass.getpass(prompt)
            except (getpass.GetPassWarning, EOFError):
                raise Refused("A secure terminal prompt is unavailable.") from None
    if len(line) > 1024:
        raise Refused("Library address is too long.")
    return line.strip()


def player_origin(address):
    try:
        url = URL(address)
        if url.scheme == "https" and address.rstrip("/") == str(url.origin()) and url.port:
            return str(url.origin())
    except (UnicodeError, ValueError):
        pass
    raise Refused("Enter only the HTTPS player origin, without an invite or bookmark.")


def temporary_session(origin, cookies):
    # Only this one short-lived, host-only cookie from the new context.
    # Never inspect another profile or the provider's cookies.
    for cookie in cookies:
        if (
            cookie["name"] == COOKIE
            and cookie["domain"] == URL(origin).host
            and cookie["path"] == "/"
            and cookie["secure"]
            and cookie["httpOnly"]
            and cookie["sameSite"] == "Lax"
            and cookie["expires"] == -1
        ):
            return Access(origin, cookie["value"], account=True)
    raise Refused("Use a temporary sign-in. Leave Remember this device unchecked.")


async def account_session(page, origin, *, wait_ms=300_000):
    await page.wait_for_url(origin + "/", timeout=wait_ms)
    return temporary_session(origin, await page.context.cookies(origin))


async def sign_in(origin):
    """Use the existing OIDC page and its login binding in a disposable profile."""
    from playwright.async_api import Error, async_playwright

    origin = player_origin(origin)
    print("Sign in as an invited player in the new window. Leave Remember this device unchecked.")
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=False, chromium_sandbox=True)
            try:
                context = await browser.new_context(accept_downloads=False)
                page = await context.new_page()
                await page.goto(origin + "/signin")
                return await account_session(page, origin)
            finally:
                await browser.close()
    except Error:
        raise Refused(
            "Sign-in failed. Check the HTTPS origin and sandboxed Chromium installation."
        ) from None


def private_process():
    # Do this before constructing TLS contexts or starting a Playwright driver.
    for name in ("DEBUG", "PWDEBUG", "NODE_DEBUG", "SSLKEYLOGFILE", "CHROME_LOG_FILE"):
        os.environ.pop(name, None)
    os.umask(0o077)
