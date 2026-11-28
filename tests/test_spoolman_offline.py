import asyncio
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "component"))
import spoolman_offline as so  # noqa: E402

SPOOLS = [
    {"id": 1, "archived": False, "remaining_weight": 500.0, "used_weight": 500.0,
     "remaining_length": 167000.0, "used_length": 167000.0,
     "filament": {"name": "White", "density": 1.25, "diameter": 1.75}},
    {"id": 2, "archived": True, "remaining_weight": 1.0, "used_weight": 999.0,
     "filament": {"name": "Old", "density": 1.25, "diameter": 1.75}},
]
# grams in 1000 mm of 1.75 mm filament at 1.25 g/cm3
G_PER_M = 3.14159265358979 * 0.875 ** 2 * 1000 / 1000 * 1.25


class Response:
    def __init__(self, data=None, status=200):
        self.data, self.status_code = data, status

    def has_error(self):
        return self.status_code >= 400

    def json(self):
        return self.data


class Http:
    def __init__(self):
        self.gets = 0
        self.fail = False

    async def get(self, url, **kwargs):
        self.gets += 1
        if self.fail:
            return Response(status=599)
        return Response(json.loads(json.dumps(SPOOLS)))


class Spoolman:
    """The parts of Moonraker's SpoolManager the component touches."""
    def __init__(self):
        self.pending_reports = {}
        self.spoolman_url = "http://spoolman/api"
        self.http_client = Http()
        self.online = True
        self.sent = []

    def connected(self):
        return self.online

    def _add_extrusion(self, spool_id, length):
        self.pending_reports[spool_id] = self.pending_reports.get(spool_id, 0) + length

    async def report_extrusion(self, eventtime):
        if self.online:
            pending, self.pending_reports = self.pending_reports, {}
            self.sent.extend(pending.items())
        return eventtime + 5


class Request:
    def __init__(self, **args):
        self.args = args

    def get_str(self, key, default=None):
        return self.args.get(key, default)

    def get_boolean(self, key, default=False):
        return self.args.get(key, default)


async def stock_proxy_offline(web_request):
    raise RuntimeError("Spoolman server not available")


def run(coro):
    return asyncio.run(coro)


class CoreTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.spoolman = Spoolman()
        self.core = so.OfflineCore(self.spoolman, self.dir)

    def restart(self):
        spoolman = Spoolman()
        spoolman.online = False
        return spoolman, so.OfflineCore(spoolman, self.dir)

    def proxy(self, core, path, original=stock_proxy_offline, **extra):
        req = Request(request_method="GET", path=path, **extra)
        return run(core.proxy(req, original))

    def test_offline_usage_survives_restart(self):
        self.spoolman.online = False
        self.spoolman._add_extrusion(1, 1000.0)
        run(self.core.tick())
        spoolman, _ = self.restart()
        self.assertEqual(spoolman.pending_reports, {1: 1000.0})

    def test_restored_usage_is_sent_once_and_not_replayed(self):
        self.spoolman.online = False
        self.spoolman._add_extrusion(1, 1000.0)
        run(self.core.tick())
        spoolman, core = self.restart()
        spoolman.online = True
        run(core.report(0.0, spoolman.report_extrusion))
        self.assertEqual(spoolman.sent, [(1, 1000.0)])
        again, _ = self.restart()
        self.assertEqual(again.pending_reports, {})

    def test_online_transient_queue_is_not_written(self):
        self.spoolman._add_extrusion(1, 10.0)
        run(self.core.tick())
        spoolman, _ = self.restart()
        self.assertEqual(spoolman.pending_reports, {})

    def test_save_on_close(self):
        self.spoolman.online = False
        self.spoolman._add_extrusion(1, 42.0)
        self.core.save_queue()
        spoolman, _ = self.restart()
        self.assertEqual(spoolman.pending_reports, {1: 42.0})

    def test_offline_list_subtracts_pending_and_marks_name(self):
        run(self.core.tick())
        self.spoolman.online = False
        self.spoolman._add_extrusion(1, 1000.0)
        spools = self.proxy(self.core, "/v1/spool")
        self.assertEqual([s["id"] for s in spools], [1])
        self.assertAlmostEqual(spools[0]["remaining_weight"], 500 - G_PER_M, places=3)
        self.assertAlmostEqual(spools[0]["used_weight"], 500 + G_PER_M, places=3)
        self.assertAlmostEqual(spools[0]["remaining_length"], 166000.0)
        self.assertEqual(spools[0]["filament"]["name"], "White [offline]")
        # the cache itself must stay untouched
        again = self.proxy(self.core, "/v1/spool")
        self.assertEqual(again[0]["remaining_weight"], spools[0]["remaining_weight"])
        self.assertEqual(again[0]["filament"]["name"], "White [offline]")

    def test_offline_archived_single_and_v2(self):
        run(self.core.tick())
        self.spoolman.online = False
        both = self.proxy(self.core, "/v1/spool?allow_archived=true")
        self.assertEqual(len(both), 2)
        by_query = self.proxy(self.core, "/v1/spool", query="allow_archived=true")
        self.assertEqual(len(by_query), 2)
        one = self.proxy(self.core, "/v1/spool/1")
        self.assertEqual(one["id"], 1)
        v2 = self.proxy(self.core, "/v1/spool/1", use_v2_response=True)
        self.assertIsNone(v2["error"])
        self.assertEqual(v2["response"]["id"], 1)

    def test_cache_survives_restart(self):
        run(self.core.tick())
        _, core = self.restart()
        self.assertEqual(len(self.proxy(core, "/v1/spool")), 1)

    def test_remaining_never_negative(self):
        run(self.core.tick())
        self.spoolman.online = False
        self.spoolman._add_extrusion(1, 10_000_000.0)
        spools = self.proxy(self.core, "/v1/spool")
        self.assertEqual(spools[0]["remaining_weight"], 0)
        self.assertEqual(spools[0]["remaining_length"], 0)

    def test_without_cache_or_for_other_requests_stock_behaviour(self):
        self.spoolman.online = False
        with self.assertRaises(RuntimeError):
            self.proxy(self.core, "/v1/spool")
        self.spoolman.online = True
        run(self.core.tick())
        self.spoolman.online = False
        with self.assertRaises(RuntimeError):
            self.proxy(self.core, "/v1/vendor")
        with self.assertRaises(RuntimeError):
            self.proxy(self.core, "/v1/spool/99")
        with self.assertRaises(RuntimeError):
            run(self.core.proxy(Request(request_method="PATCH", path="/v1/spool/1"),
                                stock_proxy_offline))

    def test_online_passes_through_and_falls_back_on_failure(self):
        run(self.core.tick())

        async def ok(web_request):
            return "live"

        async def v2_error(web_request):
            return {"response": None, "error": {"status_code": 599}}

        self.assertEqual(self.proxy(self.core, "/v1/spool", ok), "live")
        # connection died but the websocket has not noticed yet
        self.assertEqual(self.proxy(self.core, "/v1/spool")[0]["id"], 1)
        res = self.proxy(self.core, "/v1/spool", v2_error, use_v2_response=True)
        self.assertEqual(res["response"][0]["id"], 1)

    def test_real_4xx_answer_is_not_hidden_by_the_cache(self):
        run(self.core.tick())

        async def deleted(web_request):
            error = RuntimeError("not found")
            error.status_code = 404
            raise error

        with self.assertRaises(RuntimeError):
            self.proxy(self.core, "/v1/spool/1", deleted)

    def test_cache_refresh_failure_keeps_old_cache(self):
        run(self.core.tick())
        self.spoolman.http_client.fail = True
        run(self.core.tick())
        self.spoolman.online = False
        self.assertEqual(len(self.proxy(self.core, "/v1/spool")), 1)

    def test_backlog_flush_refreshes_cache_at_once(self):
        self.spoolman.online = False
        self.spoolman._add_extrusion(1, 5.0)
        run(self.core.tick())
        self.spoolman.online = True
        before = self.spoolman.http_client.gets
        run(self.core.report(0.0, self.spoolman.report_extrusion))
        self.assertEqual(self.spoolman.http_client.gets, before + 1)
        # an ordinary online report does not hit the server again
        self.spoolman._add_extrusion(1, 5.0)
        run(self.core.report(5.0, self.spoolman.report_extrusion))
        self.assertEqual(self.spoolman.http_client.gets, before + 1)

    def test_partial_flush_then_disconnect_is_saved_at_once(self):
        self.spoolman.online = False
        self.spoolman._add_extrusion(1, 5.0)
        self.spoolman._add_extrusion(2, 7.0)
        run(self.core.tick())

        async def partial(eventtime):
            taken, self.spoolman.pending_reports = self.spoolman.pending_reports, {}
            self.spoolman._add_extrusion(2, taken[2])  # only spool 1 went out
            self.spoolman.online = False
            return eventtime + 5

        self.spoolman.online = True
        run(self.core.report(0.0, partial))
        spoolman, _ = self.restart()
        self.assertEqual(spoolman.pending_reports, {2: 7.0})

    def test_tick_during_report_does_not_drop_in_flight_usage(self):
        self.spoolman.online = False
        self.spoolman._add_extrusion(1, 5.0)
        run(self.core.tick())

        async def scenario():
            gate = asyncio.Event()

            async def slow(eventtime):
                taken, self.spoolman.pending_reports = self.spoolman.pending_reports, {}
                await gate.wait()
                for sid, used in taken.items():
                    self.spoolman._add_extrusion(sid, used)  # send failed
                return eventtime + 5

            self.spoolman.online = True
            task = asyncio.ensure_future(self.core.report(0.0, slow))
            await asyncio.sleep(0)
            await self.core.tick()
            with open(os.path.join(self.dir, "queue.json")) as f:
                self.assertEqual(json.load(f), {"1": 5.0})
            gate.set()
            await task

        run(scenario())

    def test_corrupt_files_are_ignored(self):
        for name in ("queue.json", "spools.json"):
            with open(os.path.join(self.dir, name), "w") as f:
                f.write("{broken")
        spoolman, core = self.restart()
        self.assertEqual(spoolman.pending_reports, {})
        self.assertTrue(os.path.exists(os.path.join(self.dir, "queue.json.corrupt")))

    def test_incompatible_moonraker_is_detected(self):
        self.assertEqual(so.missing_internals(Spoolman()), [])
        broken = Spoolman()
        del broken.pending_reports
        self.assertEqual(so.missing_internals(broken), ["pending_reports"])


if __name__ == "__main__":
    unittest.main()
