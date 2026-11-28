# Offline cache for Moonraker's [spoolman] component.
#
# While Spoolman is reachable the spool list is cached on disk once per
# interval. While it is not, spool reads going through Moonraker's Spoolman
# proxy are answered from that cache, with the not yet reported usage
# subtracted. The stock queue of unreported usage is saved to disk, so it
# survives a restart or a power cut; the stock component still does all the
# reporting, so nothing is counted twice.
#
# Copyright (C) 2026  jigurdas
#
# This file may be distributed under the terms of the GNU GPLv3 license.

import copy
import json
import logging
import math
import os
from urllib.parse import parse_qs, urlsplit

PROXY_ENDPOINT = "/server/spoolman/proxy"
SPOOL_PATH = "/v1/spool"
INTERNALS = ("pending_reports", "_add_extrusion", "report_extrusion",
             "connected", "spoolman_url", "http_client")


def missing_internals(spoolman):
    return [name for name in INTERNALS if not hasattr(spoolman, name)]


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        logging.exception("spoolman_offline: unreadable file %s" % (path,))
        try:
            os.replace(path, path + ".corrupt")
        except OSError:
            pass
        return None


def _write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _adjust(spool, used_length):
    """Copy of a cached spool with the unreported usage applied."""
    spool = copy.deepcopy(spool)
    filament = spool.get("filament") or {}
    if "name" in filament:
        # ASCII only: the GuppyScreen fonts have no Cyrillic
        filament["name"] = "%s [offline]" % (filament["name"],)
    density = filament.get("density")
    diameter = filament.get("diameter")
    used_weight = None
    if density and diameter:
        # mm * mm2 = mm3; /1000 = cm3; * g/cm3 = g
        used_weight = (used_length * math.pi * (diameter / 2.) ** 2
                       / 1000. * density)
    for left, used, delta in (
            ("remaining_weight", "used_weight", used_weight),
            ("remaining_length", "used_length", used_length)):
        if delta is None:
            continue
        if spool.get(left) is not None:
            spool[left] = max(0, spool[left] - delta)
        if spool.get(used) is not None:
            spool[used] += delta
    return spool


class OfflineCore:
    """Everything that does not need a running Moonraker."""

    def __init__(self, spoolman, data_dir):
        self.spoolman = spoolman
        os.makedirs(data_dir, exist_ok=True)
        self.queue_path = os.path.join(data_dir, "queue.json")
        self.cache_path = os.path.join(data_dir, "spools.json")
        self.reporting = False
        cache = _read_json(self.cache_path)
        self.cache = cache if isinstance(cache, list) else None
        self.saved_queue = self._load_queue()
        for spool_id, used in self.saved_queue.items():
            spoolman._add_extrusion(int(spool_id), used)
        if self.saved_queue:
            logging.info("spoolman_offline: restored unreported usage %s"
                         % (self.saved_queue,))

    def _load_queue(self):
        data = _read_json(self.queue_path)
        try:
            return {str(int(k)): float(v) for k, v in data.items()}
        except (AttributeError, TypeError, ValueError):
            return {}

    # Queue of unreported usage

    def save_queue(self):
        queue = {str(k): v
                 for k, v in self.spoolman.pending_reports.items()}
        if queue == self.saved_queue:
            return
        try:
            _write_json(self.queue_path, queue)
            self.saved_queue = queue
        except OSError:
            logging.exception("spoolman_offline: can't save the usage queue")

    async def report(self, eventtime, original):
        """Wraps the stock report timer."""
        self.reporting = True
        try:
            next_time = await original(eventtime)
        finally:
            self.reporting = False
        # A saved backlog that has just been sent must leave the disk at
        # once, otherwise a power cut would report it a second time
        if self.saved_queue:
            self.save_queue()
            if self.spoolman.connected():
                await self.refresh_cache()
        return next_time

    # Spool cache

    async def refresh_cache(self):
        try:
            response = await self.spoolman.http_client.get(
                "%s%s?allow_archived=true"
                % (self.spoolman.spoolman_url, SPOOL_PATH),
                connect_timeout=3., request_timeout=10.)
            if response.has_error():
                return
            spools = response.json()
            if not isinstance(spools, list) or spools == self.cache:
                return
            _write_json(self.cache_path, spools)
            self.cache = spools
        except Exception:
            logging.exception("spoolman_offline: can't refresh the cache")

    async def tick(self):
        """Runs once per interval."""
        if self.reporting:
            # the queue is partly in flight right now; keep the file as is
            return
        online = self.spoolman.connected()
        # Online the queue only holds a few seconds of usage that is about
        # to be sent, so it is not worth saving (and could be replayed)
        if not online or self.saved_queue:
            self.save_queue()
        if online:
            await self.refresh_cache()

    # Proxy

    def _cached(self, web_request):
        """(True, result) when the request can be answered from the cache."""
        if self.cache is None:
            return False, None
        if web_request.get_str("request_method", "") != "GET":
            return False, None
        url = urlsplit(web_request.get_str("path", ""))
        query = parse_qs(url.query)
        query.update(parse_qs(web_request.get_str("query", None) or ""))
        pending = self.spoolman.pending_reports
        path = url.path.rstrip("/")
        if path == SPOOL_PATH:
            archived = query.get("allow_archived", [""])[0].lower() == "true"
            return True, [_adjust(s, pending.get(s.get("id"), 0))
                          for s in self.cache
                          if archived or not s.get("archived")]
        for spool in self.cache:
            if path == "%s/%s" % (SPOOL_PATH, spool.get("id")):
                return True, _adjust(spool, pending.get(spool.get("id"), 0))
        return False, None

    async def proxy(self, web_request, original):
        """Wraps the stock /server/spoolman/proxy handler."""
        v2 = web_request.get_boolean("use_v2_response", False)
        failure = None
        result = None
        try:
            result = await original(web_request)
        except Exception as e:
            if 400 <= getattr(e, "status_code", 0) < 500:
                raise
            failure = e
        if failure is None:
            error = result.get("error") if v2 and isinstance(result, dict) \
                else None
            # 4xx is a real answer from Spoolman, 5xx means it is unreachable
            if not error or error.get("status_code", 0) < 500:
                return result
        found, cached = self._cached(web_request)
        if not found:
            if failure is not None:
                raise failure
            return result
        if v2:
            return {"response": cached, "response_headers": {}, "error": None}
        return cached


class SpoolmanOffline:
    def __init__(self, config):
        self.server = config.get_server()
        self.interval = config.getint("interval", default=60, minval=10)
        data_path = self.server.get_app_args()["data_path"]
        data_dir = os.path.expanduser(config.get(
            "data_dir", os.path.join(data_path, "spoolman-offline")))
        self.core = None
        self.timer = None
        spoolman = self.server.load_component(config, "spoolman")
        try:
            self._install(spoolman, data_dir)
        except Exception as e:
            logging.exception("spoolman_offline: disabled")
            self.server.add_warning(
                "spoolman_offline is disabled, Spoolman works without the "
                "offline cache: %s" % (e,))

    def _install(self, spoolman, data_dir):
        from ..common import APIDefinition
        missing = missing_internals(spoolman)
        timer = getattr(spoolman, "report_timer", None)
        api = APIDefinition._cache.get(PROXY_ENDPOINT)
        if not hasattr(timer, "callback"):
            missing.append("report_timer.callback")
        if api is None or not hasattr(api, "callback"):
            missing.append(PROXY_ENDPOINT)
        if missing:
            raise RuntimeError("incompatible Moonraker version, missing %s"
                               % (", ".join(missing),))
        core = OfflineCore(spoolman, data_dir)
        stock_report = timer.callback
        stock_proxy = api.callback

        async def report(eventtime):
            return await core.report(eventtime, stock_report)

        async def proxy(web_request):
            return await core.proxy(web_request, stock_proxy)

        timer.callback = report
        # APIDefinition is a frozen dataclass
        object.__setattr__(api, "callback", proxy)
        self.core = core
        self.timer = self.server.get_event_loop().register_timer(self._tick)

    async def component_init(self):
        if self.timer is not None:
            # give the stock component a moment to connect
            self.timer.start(delay=5.)

    async def _tick(self, eventtime):
        try:
            await self.core.tick()
        except Exception:
            logging.exception("spoolman_offline: update failed")
        return self.server.get_event_loop().get_loop_time() + self.interval

    async def close(self):
        if self.timer is not None:
            self.timer.stop()
        if self.core is not None and not self.core.reporting:
            self.core.save_queue()


def load_component(config):
    return SpoolmanOffline(config)
