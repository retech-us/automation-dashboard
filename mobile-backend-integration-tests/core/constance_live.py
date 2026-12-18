"""Read one instance's Constance settings page with the username and password the user types in.

The dashboard sends the username and password once, for a sign-in. This module signs in the way a
person does (the Django admin login form), reads the Constance settings page and returns the values.
The password is never stored, returned or logged. After a successful sign-in the session cookies
Django issues are kept in memory, for up to SESSION_TTL_S, so later reads can run without the
password. They are never written to disk. Nothing is written on the instance.
"""

import datetime
import html.parser
import http.cookiejar
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

LOGIN_PATH = "/admin/login/"
CONSTANCE_PATH = "/admin/constance/config/"
TIMEOUT_S = 25
SESSION_TTL_S = 8 * 3600
SIGN_IN_NEEDED = "Sign in with this instance's username and password to read its live values."
# Names that look like secrets are never returned, even if the page shows them.
SECRET_NAME = re.compile(r"PASSWORD|SECRET|TOKEN|API_KEY|PRIVATE|CREDENTIAL", re.IGNORECASE)


class ReadError(Exception):
    """A read that did not produce values. The message is fixed text: no URL, no credentials."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


class _FormParser(html.parser.HTMLParser):
    """Collect a page's form fields: hidden tokens, current values, and whether a sign-in form is present.

    Password-type fields are never collected, so a secret-style setting is not returned.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = {}
        self.values = {}
        self.has_login_form = False
        self._textarea = None
        self._select = None
        self._select_value = None
        self._select_first = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        name = a.get("name") or ""
        if tag == "input":
            kind = (a.get("type") or "text").lower()
            if kind == "password":
                if name == "password":
                    self.has_login_form = True
                return
            if not name:
                return
            if kind == "hidden":
                self.hidden[name] = a.get("value") or ""
            elif kind == "checkbox":
                self.values[name] = "checked" in a
            elif kind == "radio":
                if "checked" in a:
                    self.values[name] = a.get("value") or ""
            elif kind not in ("submit", "button", "reset", "image", "file"):
                self.values[name] = a.get("value") or ""
        elif tag == "textarea" and name:
            self._textarea = name
            self.values[name] = ""
        elif tag == "select" and name:
            self._select = name
            self._select_value = None
            self._select_first = None
        elif tag == "option" and self._select is not None:
            value = a.get("value") or ""
            if self._select_first is None:
                self._select_first = value
            if "selected" in a:
                self._select_value = value

    def handle_endtag(self, tag):
        if tag == "textarea" and self._textarea is not None:
            self.values[self._textarea] = self.values[self._textarea].strip()
            self._textarea = None
        elif tag == "select" and self._select is not None:
            chosen = self._select_value if self._select_value is not None else (self._select_first or "")
            self.values[self._select] = chosen
            self._select = None

    def handle_data(self, data):
        if self._textarea is not None:
            self.values[self._textarea] += data


def _parse(markup):
    parser = _FormParser()
    parser.feed(markup or "")
    return parser


# Signed-in sessions, keyed by instance URL. Holds the cookie jar only, never the password.
_SESSIONS = {}
_SESSIONS_LOCK = threading.Lock()


def _new_opener(ssl_context=None):
    handlers = [urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())]
    if ssl_context is not None:
        handlers.append(urllib.request.HTTPSHandler(context=ssl_context))
    return urllib.request.build_opener(*handlers)


def _request(opener, url, form=None, referer=None, timeout=TIMEOUT_S):
    """Return (page text, URL the request ended on, after any redirects)."""
    headers = {"Accept": "text/html"}
    if referer:
        headers["Referer"] = referer
    body = urllib.parse.urlencode(form).encode("utf-8") if form is not None else None
    req = urllib.request.Request(url, data=body, headers=headers)
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace"), resp.geturl()
    except urllib.error.HTTPError as err:
        if err.code == 404:
            raise ReadError("not_available", "This instance has no Constance settings page at " + CONSTANCE_PATH + ".")
        raise ReadError("error", f"The instance answered HTTP {err.code}.")
    except urllib.error.URLError:
        raise ReadError("error", "The instance could not be reached.")


def _path(url):
    return urllib.parse.urlsplit(url).path.rstrip("/")


def _login_token(opener, base):
    text, final = _request(opener, base + LOGIN_PATH)
    if _path(final) != LOGIN_PATH.rstrip("/"):
        # Typical when the admin pages are only reachable from some networks: the server is sent to another page.
        raise ReadError(
            "not_available",
            "The sign-in page at " + LOGIN_PATH + " sent this server to another page. The admin pages are reachable "
            "only from the VPN, so sign-in must run from a runner on a computer connected to the VPN.",
        )
    token = _parse(text).hidden.get("csrfmiddlewaretoken")
    if not token:
        raise ReadError("not_available", "This instance has no sign-in page at " + LOGIN_PATH + ".")
    return token


def _read_page(opener, base):
    """The Constance page, or None when the session is not signed in (the instance sent it to sign-in)."""
    text, final = _request(opener, base + CONSTANCE_PATH)
    page = _parse(text)
    if page.has_login_form or _path(final) == LOGIN_PATH.rstrip("/"):
        return None
    return page


def _result(page):
    values = {name: value for name, value in page.values.items() if not SECRET_NAME.search(name)}
    if not values:
        raise ReadError("error", "The Constance page had no settings in it.")
    return {
        "status": "ok",
        "values": values,
        "count": len(values),
        "fetched_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def _store_session(base, opener):
    with _SESSIONS_LOCK:
        _SESSIONS[base] = {"opener": opener, "expires": time.time() + SESSION_TTL_S}


def _live_session(base):
    with _SESSIONS_LOCK:
        session = _SESSIONS.get(base)
        if session is not None and session["expires"] <= time.time():
            _SESSIONS.pop(base, None)
            session = None
    return session


def forget_session(instance_url):
    """Drop the sign-in kept for an instance. Returns True if there was one."""
    base = str(instance_url).rstrip("/")
    with _SESSIONS_LOCK:
        return _SESSIONS.pop(base, None) is not None


def read_constance_values(instance_url, username, password, ssl_context=None, verification_code=""):
    """Sign in to one instance's admin and return its current Constance values.

    Returns {'status': 'ok', 'values': {...}, 'count': n, 'fetched_at': iso} and keeps the sign-in for
    later reads, or raises ReadError. A new sign-in replaces any sign-in kept before.
    """
    base = str(instance_url).rstrip("/")
    forget_session(base)
    opener = _new_opener(ssl_context)
    try:
        token = _login_token(opener, base)
        form = {"csrfmiddlewaretoken": token, "username": username, "password": password, "next": CONSTANCE_PATH}
        if verification_code:
            form["verification_code"] = verification_code
        _request(opener, base + LOGIN_PATH, form=form, referer=base + LOGIN_PATH)
        page = _read_page(opener, base)
    except ReadError:
        raise
    except Exception as exc:  # report the class only; messages can echo the URL or credentials
        raise ReadError("error", f"The read failed ({type(exc).__name__}).")
    if page is None:
        raise ReadError(
            "sign_in_refused",
            "The instance refused this username and password, or this account cannot open its admin. "
            "If the account uses a verification code, enter the current code and try again.",
        )
    _store_session(base, opener)
    return _result(page)


def read_cached_values(instance_url):
    """Read the values again with the sign-in this process already holds for the instance.

    Raises ReadError('sign_in_needed') when there is no sign-in, or it has ended.
    """
    base = str(instance_url).rstrip("/")
    session = _live_session(base)
    if session is None:
        raise ReadError("sign_in_needed", SIGN_IN_NEEDED)
    try:
        page = _read_page(session["opener"], base)
    except ReadError:
        raise
    except Exception as exc:
        raise ReadError("error", f"The read failed ({type(exc).__name__}).")
    if page is None:
        forget_session(base)
        raise ReadError("sign_in_needed", "The sign-in for this instance has ended. Sign in again to read its values.")
    return _result(page)
