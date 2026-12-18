"""Read one instance's Constance settings page with the username and password the user types in.

The dashboard sends the username and password once, for this read only. This module signs in the
way a person does (the Django admin login form), reads the Constance settings page and returns the
values. The password, the session cookies and the CSRF token are never returned, stored or logged.
Nothing is written on the instance.
"""

import datetime
import html.parser
import http.cookiejar
import re
import urllib.error
import urllib.parse
import urllib.request

LOGIN_PATH = "/admin/login/"
CONSTANCE_PATH = "/admin/constance/config/"
TIMEOUT_S = 25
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


def _request(opener, url, form=None, referer=None, timeout=TIMEOUT_S):
    headers = {"Accept": "text/html"}
    if referer:
        headers["Referer"] = referer
    body = urllib.parse.urlencode(form).encode("utf-8") if form is not None else None
    req = urllib.request.Request(url, data=body, headers=headers)
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as err:
        if err.code == 404:
            raise ReadError("not_available", "This instance has no Constance settings page at " + CONSTANCE_PATH + ".")
        raise ReadError("error", f"The instance answered HTTP {err.code}.")
    except urllib.error.URLError:
        raise ReadError("error", "The instance could not be reached.")


def read_constance_values(instance_url, username, password, ssl_context=None):
    """Sign in to one instance's admin and return its current Constance values.

    Returns {'status': 'ok', 'values': {...}, 'count': n, 'fetched_at': iso}, or raises ReadError.
    """
    base = str(instance_url).rstrip("/")
    handlers = [urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())]
    if ssl_context is not None:
        handlers.append(urllib.request.HTTPSHandler(context=ssl_context))
    opener = urllib.request.build_opener(*handlers)

    login_url = base + LOGIN_PATH
    try:
        token = _parse(_request(opener, login_url)).hidden.get("csrfmiddlewaretoken")
        if not token:
            raise ReadError("not_available", "This instance has no sign-in page at " + LOGIN_PATH + ".")
        _request(
            opener,
            login_url,
            form={"csrfmiddlewaretoken": token, "username": username, "password": password, "next": CONSTANCE_PATH},
            referer=login_url,
        )
        page = _parse(_request(opener, base + CONSTANCE_PATH))
    except ReadError:
        raise
    except Exception as exc:  # report the class only; messages can echo the URL or credentials
        raise ReadError("error", f"The read failed ({type(exc).__name__}).")

    if page.has_login_form:
        raise ReadError(
            "sign_in_refused",
            "The instance refused this username and password, or this account cannot open its admin.",
        )
    values = {name: value for name, value in page.values.items() if not SECRET_NAME.search(name)}
    if not values:
        raise ReadError("error", "The Constance page had no settings in it.")
    return {
        "status": "ok",
        "values": values,
        "count": len(values),
        "fetched_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
