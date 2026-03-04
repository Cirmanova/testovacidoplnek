# -*- coding: utf-8 -*-
from __future__ import print_function, unicode_literals

import os
import uuid
import datetime
import json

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

# --- MySQL settings (user provided) ---
MYSQL_HOST = "localhost"
MYSQL_DB = "streamcinema"
MYSQL_USER = "pepa"
MYSQL_PASS = "pepa"
MYSQL_TABLE = "sc_movies"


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
    _db_driver = None
    _db_conn = None
    _db_last_fail = None  # datetime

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
    def _safe_json_loads(raw_bytes):
        """Try to parse JSON from bytes; return dict/list or None."""
        try:
            if raw_bytes is None:
                return None
            if isinstance(raw_bytes, bytes):
                text = raw_bytes.decode("utf-8", "replace").strip()
            else:
                text = str(raw_bytes).strip()
            if not text:
                return None
            if not (text.startswith("{") or text.startswith("[")):
                return None
            return json.loads(text)
        except Exception:
            return None

    @staticmethod
    def _is_movie_list_payload(obj):
        """
        Detect payload structure containing list of movies.
        Expected: dict with key 'menu' as list of dict items.
        """
        try:
            if not isinstance(obj, dict):
                return False
            menu = obj.get("menu")
            if not isinstance(menu, list) or len(menu) == 0:
                return False
            sample = menu[0]
            if not isinstance(sample, dict):
                return False
            if "info" in sample and ("unique_ids" in sample or "id" in sample):
                return True
            for it in menu[:10]:
                if isinstance(it, dict) and "info" in it and ("unique_ids" in it or "id" in it):
                    return True
            return False
        except Exception:
            return False

    @staticmethod
    def _join_list(val):
        if val is None:
            return None
        if isinstance(val, list):
            try:
                return ", ".join([str(x) for x in val])
            except Exception:
                return ", ".join([repr(x) for x in val])
        return str(val)

    @staticmethod
    def _parse_dt(val):
        if not val:
            return None
        if isinstance(val, (datetime.datetime, datetime.date)):
            try:
                return val
            except Exception:
                return None
        s = str(val).strip()
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.datetime.strptime(s, fmt)
            except Exception:
                pass
        return None

    @staticmethod
    def _get_i18n(item, lang, key):
        try:
            return (item.get("i18n_info", {}) or {}).get(lang, {}).get(key)
        except Exception:
            return None

    @staticmethod
    def _get_art(item, lang, key):
        try:
            return (item.get("i18n_art", {}) or {}).get(lang, {}).get(key)
        except Exception:
            return None

    @staticmethod
    def _get_db_driver():
        """
        Best-effort: try mysql-connector-python first, then PyMySQL, then MySQLdb.
        Kodi Python environments vary, so we keep it optional.
        """
        if Http._db_driver is not None:
            return Http._db_driver

        try:
            import mysql.connector  # type: ignore
            Http._db_driver = ("mysql.connector", mysql.connector)
            return Http._db_driver
        except Exception:
            pass

        try:
            import pymysql  # type: ignore
            Http._db_driver = ("pymysql", pymysql)
            return Http._db_driver
        except Exception:
            pass

        try:
            import MySQLdb  # type: ignore
            Http._db_driver = ("MySQLdb", MySQLdb)
            return Http._db_driver
        except Exception:
            pass

        Http._db_driver = (None, None)
        return Http._db_driver

    @staticmethod
    def _db_connect():
        """
        Open or reuse DB connection.
        Avoid hammering if it keeps failing: wait ~60s between attempts.
        """
        name, drv = Http._get_db_driver()
        if drv is None:
            return None

        now = datetime.datetime.now()
        if Http._db_last_fail and (now - Http._db_last_fail).total_seconds() < 60:
            return None

        if Http._db_conn is not None:
            try:
                if name == "mysql.connector":
                    if Http._db_conn.is_connected():
                        return Http._db_conn
                else:
                    try:
                        Http._db_conn.ping(reconnect=True)
                        return Http._db_conn
                    except Exception:
                        pass
            except Exception:
                pass

        try:
            if name == "mysql.connector":
                conn = drv.connect(
                    host=MYSQL_HOST,
                    user=MYSQL_USER,
                    password=MYSQL_PASS,
                    database=MYSQL_DB,
                    autocommit=False,
                    charset="utf8mb4",
                    collation="utf8mb4_unicode_ci",
                )
            elif name == "pymysql":
                conn = drv.connect(
                    host=MYSQL_HOST,
                    user=MYSQL_USER,
                    password=MYSQL_PASS,
                    database=MYSQL_DB,
                    autocommit=False,
                    charset="utf8mb4",
                )
            else:
                conn = drv.connect(
                    host=MYSQL_HOST,
                    user=MYSQL_USER,
                    passwd=MYSQL_PASS,
                    db=MYSQL_DB,
                    charset="utf8mb4",
                    use_unicode=True,
                )
            Http._db_conn = conn
            return conn
        except Exception as e:
            Http._db_last_fail = now
            debug("MySQL connect failed: {}".format(e))
            return None

    @staticmethod
    def _upsert_movies(menu_items):
        """
        Insert/update movies into sc_movies.
        Requires table schema matching the earlier suggested single-table design.
        """
        conn = Http._db_connect()
        if conn is None:
            return False

        now = datetime.datetime.now()

        sql = """
        INSERT INTO {table} (
          sc_id, item_id, item_type, play_url, lid, is_select,
          year, rating, mpaa, duration, studio, dateadded, mediatype,
          cast_text, director_text,
          csfd, imdb, tmdb, trakt,
          title_cs, plot_cs, genre_cs, country_cs, otitle_cs, sorttitle_cs,
          title_en, plot_en, genre_en, country_en, otitle_en, sorttitle_en, epname_en,
          title_sk, plot_sk, genre_sk, country_sk, otitle_sk, sorttitle_sk,
          art_thumb_cs, art_poster_cs, art_banner_cs, art_fanart_cs, art_clearart_cs, art_clearlogo_cs,
          stream_video, stream_audio, stream_filename, stream_langs, stream_grp, stream_fps, stream_flags,
          first_seen, last_seen
        ) VALUES (
          %s,%s,%s,%s,%s,%s,
          %s,%s,%s,%s,%s,%s,%s,
          %s,%s,
          %s,%s,%s,%s,
          %s,%s,%s,%s,%s,%s,
          %s,%s,%s,%s,%s,%s,%s,
          %s,%s,%s,%s,%s,%s,
          %s,%s,%s,%s,%s,%s,
          %s,%s,%s,%s,%s,%s,%s,
          %s,%s
        )
        ON DUPLICATE KEY UPDATE
          item_id=VALUES(item_id),
          item_type=VALUES(item_type),
          play_url=VALUES(play_url),
          lid=VALUES(lid),
          is_select=VALUES(is_select),
          year=VALUES(year),
          rating=VALUES(rating),
          mpaa=VALUES(mpaa),
          duration=VALUES(duration),
          studio=VALUES(studio),
          dateadded=VALUES(dateadded),
          mediatype=VALUES(mediatype),
          cast_text=VALUES(cast_text),
          director_text=VALUES(director_text),
          csfd=VALUES(csfd),
          imdb=VALUES(imdb),
          tmdb=VALUES(tmdb),
          trakt=VALUES(trakt),
          title_cs=VALUES(title_cs),
          plot_cs=VALUES(plot_cs),
          genre_cs=VALUES(genre_cs),
          country_cs=VALUES(country_cs),
          otitle_cs=VALUES(otitle_cs),
          sorttitle_cs=VALUES(sorttitle_cs),
          title_en=VALUES(title_en),
          plot_en=VALUES(plot_en),
          genre_en=VALUES(genre_en),
          country_en=VALUES(country_en),
          otitle_en=VALUES(otitle_en),
          sorttitle_en=VALUES(sorttitle_en),
          epname_en=VALUES(epname_en),
          title_sk=VALUES(title_sk),
          plot_sk=VALUES(plot_sk),
          genre_sk=VALUES(genre_sk),
          country_sk=VALUES(country_sk),
          otitle_sk=VALUES(otitle_sk),
          sorttitle_sk=VALUES(sorttitle_sk),
          art_thumb_cs=VALUES(art_thumb_cs),
          art_poster_cs=VALUES(art_poster_cs),
          art_banner_cs=VALUES(art_banner_cs),
          art_fanart_cs=VALUES(art_fanart_cs),
          art_clearart_cs=VALUES(art_clearart_cs),
          art_clearlogo_cs=VALUES(art_clearlogo_cs),
          stream_video=VALUES(stream_video),
          stream_audio=VALUES(stream_audio),
          stream_filename=VALUES(stream_filename),
          stream_langs=VALUES(stream_langs),
          stream_grp=VALUES(stream_grp),
          stream_fps=VALUES(stream_fps),
          stream_flags=VALUES(stream_flags),
          last_seen=VALUES(last_seen)
        """.format(table=MYSQL_TABLE)

        try:
            cur = conn.cursor()
            count = 0
            for item in menu_items:
                if not isinstance(item, dict):
                    continue
                info_d = item.get("info", {}) or {}
                uids = item.get("unique_ids", {}) or {}
                stream = item.get("stream_info", {}) or {}

                sc_id = (uids.get("sc") or item.get("id") or "").strip()
                if not sc_id:
                    continue

                params = (
                    sc_id,
                    item.get("id"),
                    item.get("type"),
                    item.get("url"),
                    item.get("lid"),
                    1 if item.get("select") else 0,

                    info_d.get("year"),
                    info_d.get("rating"),
                    info_d.get("mpaa"),
                    info_d.get("duration"),
                    info_d.get("studio"),
                    Http._parse_dt(info_d.get("dateadded")),
                    info_d.get("mediatype"),

                    Http._join_list(info_d.get("cast")),
                    Http._join_list(info_d.get("director")),

                    uids.get("csfd"),
                    uids.get("imdb"),
                    uids.get("tmdb"),
                    uids.get("trakt"),

                    Http._get_i18n(item, "cs", "title"),
                    Http._get_i18n(item, "cs", "plot"),
                    Http._get_i18n(item, "cs", "genre"),
                    Http._get_i18n(item, "cs", "country"),
                    Http._get_i18n(item, "cs", "otitle"),
                    Http._get_i18n(item, "cs", "sorttitle"),

                    Http._get_i18n(item, "en", "title"),
                    Http._get_i18n(item, "en", "plot"),
                    Http._get_i18n(item, "en", "genre"),
                    Http._get_i18n(item, "en", "country"),
                    Http._get_i18n(item, "en", "otitle"),
                    Http._get_i18n(item, "en", "sorttitle"),
                    Http._get_i18n(item, "en", "epname"),

                    Http._get_i18n(item, "sk", "title"),
                    Http._get_i18n(item, "sk", "plot"),
                    Http._get_i18n(item, "sk", "genre"),
                    Http._get_i18n(item, "sk", "country"),
                    Http._get_i18n(item, "sk", "otitle"),
                    Http._get_i18n(item, "sk", "sorttitle"),

                    Http._get_art(item, "cs", "thumb"),
                    Http._get_art(item, "cs", "poster"),
                    Http._get_art(item, "cs", "banner"),
                    Http._get_art(item, "cs", "fanart"),
                    Http._get_art(item, "cs", "clearart"),
                    Http._get_art(item, "cs", "clearlogo"),

                    Http._join_list(stream.get("video")),
                    Http._join_list(stream.get("audio")),
                    stream.get("filename"),
                    Http._join_list(stream.get("langs")),
                    stream.get("grp"),
                    stream.get("fps"),
                    Http._join_list(stream.get("flags")),

                    now,
                    now,
                )

                cur.execute(sql, params)
                count += 1

            conn.commit()
            try:
                cur.close()
            except Exception:
                pass
            debug("MySQL upsert ok: {} movies".format(count))
            return True
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            debug("MySQL upsert failed: {}".format(e))
            Http._db_last_fail = datetime.datetime.now()
            return False

    @staticmethod
    def _dump_stream_cinema_exchange(method, url, response, is_stream):
        """
        1 soubor na request pro stream-cinema.online.
        Před uložením raw dat se pokusí detekovat seznam filmů a uložit filmy do MySQL.
        """
        try:
            import xbmcvfs

            # --- If response looks like movie list, store movies into DB first ---
            try:
                if not is_stream:
                    payload = Http._safe_json_loads(getattr(response, "content", None))
                    if Http._is_movie_list_payload(payload):
                        menu = payload.get("menu", []) if isinstance(payload, dict) else []
                        if isinstance(menu, list) and menu:
                            Http._upsert_movies(menu)
            except Exception as e:
                debug("Movie list detection/DB save failed: {}".format(e))

            # --- Continue with raw dump to file (original behavior) ---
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
        Stiahne obsah len ak je novší ako current_time.
        """
        try:
            debug('Http.get_newer: Checking Last-Modified for {}'.format(url))
            head_response = Http.head(url, **kwargs)

            if 'last-modified' not in head_response.headers:
                debug('Http.get_newer: No Last-Modified header, downloading normally')
                return Http.get(url, **kwargs), None

            url_time_str = head_response.headers['last-modified']
            url_datetime = parsedate_to_datetime(url_time_str)
            debug('Http.get_newer: Server Last-Modified: {}'.format(url_datetime))

            if not current_time:
                debug('Http.get_newer: No current_time provided, downloading')
                return Http.get(url, **kwargs), url_datetime

            if url_datetime > current_time:
                debug('Http.get_newer: Content is newer ({} > {}), downloading'.format(
                    url_datetime, current_time
                ))
                return Http.get(url, **kwargs), url_datetime

            debug('Http.get_newer: Content is not newer ({} <= {}), skipping download'.format(
                url_datetime, current_time
            ))
            return None, url_datetime

        except Exception as e:
            debug('Http.get_newer: Error - {}, falling back to normal GET'.format(e))
            return Http.get(url, **kwargs), None


class Sess(Http):
    @staticmethod
    def req():
        return requests.Session
