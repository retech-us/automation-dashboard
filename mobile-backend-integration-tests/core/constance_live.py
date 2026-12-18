"""Live Constance values from one instance, read with the API token the user already holds there.

The instance serves them from /api/v1/constance/values/ to superusers only, and never returns
secret-looking names. This module never returns or logs the token.
"""

import datetime
import json
import urllib.error
import urllib.request

VALUES_PATH = "/api/v1/constance/values/"
TIMEOUT_S = 20


def fetch_live_values(instance_url, token, ssl_context=None, timeout=TIMEOUT_S):
    """Return a result dict with a 'status' key.

    status is 'ok' (with 'values', 'count' and 'fetched_at'), or one of 'not_signed_in',
    'forbidden', 'not_available' and 'error' (with a 'message'). 'token_rejected' is True
    when the instance refused the token, so the caller can forget it.
    """
    request = urllib.request.Request(
        str(instance_url).rstrip("/") + VALUES_PATH,
        headers={"Authorization": f"Token {token}", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, context=ssl_context, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        if err.code == 401:
            return {
                "status": "not_signed_in",
                "message": "The sign-in for this instance has expired. Sign in again on the Intelligent Reset tab.",
                "token_rejected": True,
            }
        if err.code == 403:
            return {
                "status": "forbidden",
                "message": "This account is not a superuser on this instance, so its Constance values cannot be read.",
            }
        if err.code == 404:
            return {"status": "not_available", "message": "This instance does not have the Constance values endpoint yet."}
        return {"status": "error", "message": f"The instance returned HTTP {err.code}."}
    except (urllib.error.URLError, OSError, ValueError):
        # Report the class of problem only: messages can echo the URL.
        return {"status": "error", "message": "The instance could not be reached, or its answer was not readable."}

    values = data.get("values") if isinstance(data, dict) else None
    if not isinstance(values, dict):
        return {"status": "error", "message": "The instance answered, but not with Constance values."}
    return {
        "status": "ok",
        "values": values,
        "count": len(values),
        "fetched_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
