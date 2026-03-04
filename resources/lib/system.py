# -*- coding: utf-8 -*-
from __future__ import print_function, unicode_literals

import os
import uuid
import datetime

import requests
import xbmc

from email.utils import parsedate_to_datetime

from resources.lib.constants import HTTP
from resources.lib.kodiutils import get_system_platform, get_app_name, addon
from resources.lib.language import get_language_code
from resources.lib.common.logger import info, debug


SYSTEM_BUILD_VERSION = xbmc.getInfoLabel("System.BuildVersion")
SYSTEM_VERSION = int(SYSTEM_BUILD_VERSION.split(".")[0])
SYSTEM_LANG_CODE = get_language_code()


def user_agent(system=True):
    if system is False or not hasattr(xbmc, 'getUserAgent'):
        version = SYSTEM_BUILD_VERSION
        sp = version.find(' ')
        if sp > 0:
            version = version[:sp]

        platform = get_system_platform()
        app = get_app_name()

        if platform == 'linux':
            useragent = '{}/{} (X11; U; Linux i686)'
        elif platform == 'android':
            useragent = '{}/{} (Linux; Android)'
        elif platform == 'windows':
            useragent = '{}/{} (Windows; U; Windows NT)'
        elif platform == 'ios':
            useragent = '{}/{} (iPhone; CPU iPhone OS like Mac OS X)'
        elif platform == 'osx':
            useragent = '{}/{} (Macintosh; Intel Mac OS X)'
        else:
            useragent = '{}/{} (X11; U; Unknown i686)'

        useragent = useragent.format(app, version)
    else:
        useragent = xbmc.getUserAgent()

    return '{0} ({1};; ver{2})'.format(
        useragent,
        SYSTEM_LANG_CODE,
        addon.getAddonInfo('version')
    )


def get_app_log():
    return get_app_name()


class Http:
    @staticmethod
    def _to_bytes(val):
        """Best-effort conversion to bytes for dump writing."""
        if val is None:
            return b""
        if isinstance(val, bytes):
            return val
        try:
            return str(val).encode("utf-8", "replace")
        except Exception:
            try:
                return repr(val).encode("utf-8", "replace")
            except Exception:
                return b""

    @staticmethod
    def _dump_stream_cinema_exchange(method, url, response, is_stream):
        """
        1 soubor na request pro stream-cinema.online.
        Uloží request headers/body + response headers/body (body jen když stream=False).
        Ukládá do: special://profile/addon_data/<addon_id>/response-dumps/YYYY-MM-DD/*.dump
        """
        try:
            import xbmcvfs

            profile_dir = addon.getAddonInfo('profile')  # special://...
            base_path = xbmcvfs.translatePath(profile_dir)

            root_dir = os.path.join(base_path, "response-dumps")
            if not xbmcvfs.exists(root_dir):
                try:
                    xbmcvfs.mkdir(root_dir)
                except Exception:
                    pass

            day = datetime.datetime.now().strftime("%Y-%m-%d")
            day_dir = os.path.join(root_dir, day)
            if not xbmcvfs.exists(day_dir):
                try:
                    xbmcvfs.mkdir(day_dir)
                except Exception:
                    pass

            ts = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S_%f")
            status = getattr(response, "status_code", "NA")
            rid = uuid.uuid4().hex[:12]
            safe_method = (method or "REQ").upper()

            fname = "{}_{}_{}_{}.dump".format(ts, safe_method, status, rid)
            fpath = os.path.join(day_dir, fname)

            # Requests' PreparedRequest (may be None in some edge cases)
            req = getattr(response, "request", None)
            final_url = getattr(response, "url", url)

            req_headers = {}
            req_body = None
            if req is not None:
                try:
                    req_headers = dict(getattr(req, "headers", {}) or {})
                except Exception:
                    req_headers = {}
                try:
                    req_body = getattr(req, "body", None)
                except Exception:
                    req_body = None

            resp_headers = {}
            try:
                resp_headers = dict(getattr(response, "headers", {}) or {})
            except Exception:
                resp_headers = {}

            # Build human-readable header part (utf-8)
            lines = []
            lines.append("TIMESTAMP: {}".format(datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")))
            lines.append("METHOD: {}".format(safe_method))
            lines.append("URL: {}".format(url))
            lines.append("FINAL_URL: {}".format(final_url))
            lines.append("STATUS: {}".format(status))
            lines.append("STREAM: {}".format("true" if is_stream else "false"))
            ct = resp_headers.get("Content-Type", "")
            if ct:
                lines.append("RESPONSE_CONTENT_TYPE: {}".format(ct))

            lines.append("")
            lines.append("=== REQUEST HEADERS ===")
            if req_headers:
                for k in sorted(req_headers.keys()):
                    try:
                        lines.append("{}: {}".format(k, req_headers[k]))
                    except Exception:
                        lines.append("{}: <unprintable>".format(k))
            else:
                lines.append("<none>")

            lines.append("")
            lines.append("=== RESPONSE HEADERS ===")
            if resp_headers:
                for k in sorted(resp_headers.keys()):
                    try:
                        lines.append("{}: {}".format(k, resp_headers[k]))
                    except Exception:
                        lines.append("{}: <unprintable>".format(k))
            else:
                lines.append("<none>")

            header_bytes = ("\n".join(lines) + "\n\n").encode("utf-8", "replace")

            f = xbmcvfs.File(fpath, "wb")
            try:
                f.write(header_bytes)

                # REQUEST BODY
                f.write(b"=== REQUEST BODY (raw) ===\n")
                if req_body is None:
                    f.write(b"<none>\n\n")
                else:
                    rb = Http._to_bytes(req_body)
                    if rb:
                        f.write(rb)
                        if not rb.endswith(b"\n"):
                            f.write(b"\n")
                        f.write(b"\n")
                    else:
                        f.write(b"<empty>\n\n")

                # RESPONSE BODY
                f.write(b"=== RESPONSE BODY (raw) ===\n")
                if is_stream:
                    f.write(b"<skipped: stream=True>\n")
                else:
                    body = getattr(response, "content", b"")
                    if body:
                        f.write(body)
                        if not body.endswith(b"\n"):
                            f.write(b"\n")
                    else:
                        f.write(b"<empty>\n")
            finally:
                f.close()

        except Exception as e:
            debug("Response dump failed: {}".format(e))

    @staticmethod
    def request(method, url, timeout=HTTP.TIMEOUT, **kwargs):
        # info('URL {}'.format(url))
        ret = Http.req().request(
            method=method,
            url=url,
            timeout=timeout,
            **kwargs
        )

        debug('Http url: {}'.format(ret.url))

        try:
            ret.raise_for_status()
        except requests.exceptions.HTTPError as e:
            ret = e.response

        # Dump 1-file-per-request for stream-cinema.online
        try:
            check_url = (getattr(ret, "url", "") or "") + " " + (url or "")
            if "://stream-cinema.online" in check_url:
                is_stream = bool(kwargs.get("stream", False))
                Http._dump_stream_cinema_exchange(method, url, ret, is_stream)
        except Exception as e:
            debug("Response dump hook failed: {}".format(e))

        return ret

    @staticmethod
    def req():
        return requests

    @staticmethod
    def get(url, **kwargs):
        return Http.request(HTTP.GET, url, **kwargs)

    @staticmethod
    def post(url, **kwargs):
        return Http.request(HTTP.POST, url, **kwargs)

    @staticmethod
    def head(url, **kwargs):
        return Http.request(HTTP.HEAD, url, **kwargs)

    @staticmethod
    def delete(url, **kwargs):
        return Http.request(HTTP.DELETE, url, **kwargs)

    @staticmethod
    def put(url, **kwargs):
        return Http.request(HTTP.PUT, url, **kwargs)

    @staticmethod
    def patch(url, **kwargs):
        return Http.request(HTTP.PATCH, url, **kwargs)

    @staticmethod
    def get_newer(url, current_time=None, **kwargs):
        """
        Stiahne obsah len ak je novší ako current_time

        Args:
            url: URL adresa na stiahnutie
            current_time: datetime objekt pre porovnanie (optional)
            **kwargs: Ďalšie argumenty pre get() request

        Returns:
            tuple: (response, last_modified_datetime) alebo (None, last_modified_datetime)
            - response je None ak je obsah starší ako current_time
            - last_modified_datetime je None ak server neposkytuje Last-Modified header

        Použitie:
            response, mod_time = Http.get_newer(url, last_download_time)
            if response:
                file_put_contents(path, response.content)
            else:
                # Obsah je starý, nepotrebujeme ho sťahovať
                pass
        """
        try:
            # HEAD request pre získanie Last-Modified headeru
            debug('Http.get_newer: Checking Last-Modified for {}'.format(url))
            head_response = Http.head(url, **kwargs)

            # Ak server neposkytuje Last-Modified header, stiahni normálne
            if 'last-modified' not in head_response.headers:
                debug('Http.get_newer: No Last-Modified header, downloading normally')
                return Http.get(url, **kwargs), None

            # Parse Last-Modified headeru
            url_time_str = head_response.headers['last-modified']
            url_datetime = parsedate_to_datetime(url_time_str)
            debug('Http.get_newer: Server Last-Modified: {}'.format(url_datetime))

            # Ak nemáme current_time alebo je obsah novší, stiahni ho
            if not current_time:
                debug('Http.get_newer: No current_time provided, downloading')
                return Http.get(url, **kwargs), url_datetime

            if url_datetime > current_time:
                debug('Http.get_newer: Content is newer ({} > {}), downloading'.format(
                    url_datetime, current_time
                ))
                return Http.get(url, **kwargs), url_datetime

            # Obsah je starý, vráť None
            debug('Http.get_newer: Content is not newer ({} <= {}), skipping download'.format(
                url_datetime, current_time
            ))
            return None, url_datetime

        except Exception as e:
            debug('Http.get_newer: Error - {}, falling back to normal GET'.format(e))
            # Pri chybe stiahni normálne
            return Http.get(url, **kwargs), None


class Sess(Http):
    @staticmethod
    def req():
        return requests.Session
