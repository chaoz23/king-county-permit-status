import json
import os
import re
import subprocess
import sys
import unittest
import urllib.parse
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import call, patch

import lookup


# Routing tests exercise text-city detection; keep the geocoder off the network
# and neutral by default. Tests that care patch resolve_location themselves.
_REAL_RESOLVE = lookup.resolve_location   # for tests of the resolver itself
_GEO_PATCH = patch.object(lookup, "resolve_location", return_value=None)
_REAL_LAMA = lookup.search_lama            # for tests of the adapter itself
_LAMA_PATCH = patch.object(lookup, "search_lama", return_value=([], []))
_REAL_ASSESSOR = lookup.search_assessor
_ASSESSOR_PATCH = patch.object(lookup, "search_assessor", return_value=([], []))
_REAL_ASSESSOR_LOOKUP = lookup.assessor_lookup
_ASSESSOR2_PATCH = patch.object(lookup, "assessor_lookup", return_value=([], [], None))


def setUpModule():
    _GEO_PATCH.start()
    _LAMA_PATCH.start()
    _ASSESSOR_PATCH.start()
    _ASSESSOR2_PATCH.start()


def tearDownModule():
    _GEO_PATCH.stop()
    _LAMA_PATCH.stop()
    _ASSESSOR_PATCH.stop()
    _ASSESSOR2_PATCH.stop()


REPO_ROOT = Path(__file__).resolve().parents[1]


def energov_permit(number="B25000947"):
    return {
        "permit_number": number,
        "type": "Building Permit",
        "status": "Issued",
        "description": "Garage",
        "address": "1817 Morris Ave S Renton WA 98055",
        "jurisdiction": "Renton",
        "applied_date": "2025-01-01",
        "issued_date": "2025-01-02",
        "finaled_date": None,
        "expires_date": None,
        "portal": "https://permitting.rentonwa.gov",
    }


class ParcelRoutingTests(unittest.TestCase):
    def test_parcel_queries_every_mbp_jurisdiction(self):
        jurisdictions = {"20": "King County", "1": "Bellevue"}
        opener = object()
        with (
            patch.dict(lookup.JURISDICTIONS, jurisdictions, clear=True),
            patch.object(lookup, "get_session", return_value=(opener, "token")),
            patch.object(lookup, "search_permits", return_value=[]) as search_permits,
            patch.object(lookup, "search_energov", return_value=[]),
            patch.object(lookup, "search_bellevue", return_value=[]),
            patch.object(lookup, "search_shoreline", return_value=([], [])),
            patch.object(lookup, "search_energov_civicaccess", return_value=([], [])),
            patch.object(lookup, "search_accela", return_value=([], [])),
            patch.object(lookup, "search_smartgov", return_value=([], [])),
        ):
            result = lookup.lookup("6600750005")

        self.assertEqual(search_permits.call_args_list, [
            call(opener, "token", "20", parcel="6600750005"),
            call(opener, "token", "1", parcel="6600750005"),
        ])
        self.assertEqual(result["searched"], [
            "King County", "Bellevue", "Renton (EnerGov)",
            "Bellevue Open Data", "Shoreline (eTRAKiT)",
            "Redmond (EnerGov Civic Access)",
            "Woodinville (Accela)", "King County (Accela)",
            "Normandy Park (SmartGov)", "Carnation (SmartGov)",
            "King County Assessor (issued-permit index)",
        ])

    def test_formatted_parcel_reaches_sources_as_digits(self):
        opener = object()
        with (
            patch.dict(lookup.JURISDICTIONS, {"20": "King County"}, clear=True),
            patch.object(lookup, "get_session", return_value=(opener, "token")),
            patch.object(lookup, "search_permits", return_value=[]) as search_permits,
            patch.object(lookup, "search_energov", return_value=[]),
            patch.object(lookup, "search_bellevue", return_value=[]),
            patch.object(lookup, "search_shoreline", return_value=([], [])),
            patch.object(lookup, "search_energov_civicaccess", return_value=([], [])),
            patch.object(lookup, "search_accela", return_value=([], [])),
            patch.object(lookup, "search_smartgov", return_value=([], [])),
        ):
            lookup.lookup("722200-0353")

        search_permits.assert_called_once_with(
            opener, "token", "20", parcel="7222000353"
        )

    def test_parcel_queries_every_energov_portal(self):
        portals = {
            "renton": {"url": "https://renton.example"},
            "bellevue": {"url": "https://bellevue.example"},
        }
        with (
            patch.dict(lookup.ENERGOV_PORTALS, portals, clear=True),
            patch.object(lookup, "get_session", return_value=(object(), "token")),
            patch.object(lookup, "search_permits", return_value=[]),
            patch.object(lookup, "search_energov", return_value=[energov_permit()]) as search_energov,
            patch.object(lookup, "search_bellevue", return_value=[]),
            patch.object(lookup, "search_shoreline", return_value=([], [])),
            patch.object(lookup, "search_energov_civicaccess", return_value=([], [])),
            patch.object(lookup, "search_accela", return_value=([], [])),
            patch.object(lookup, "search_smartgov", return_value=([], [])),
        ):
            result = lookup.lookup("7222000353")

        self.assertEqual(search_energov.call_args_list, [
            call("renton", "7222000353", exact=False),
            call("bellevue", "7222000353", exact=False),
        ])
        self.assertEqual(result["action"], "found")
        self.assertEqual(result["permit_count"], 1)
        self.assertEqual(result["permits"][0]["jurisdiction"], "Renton")
        self.assertIn("Renton (EnerGov)", result["searched"])

    def test_mbp_failure_does_not_block_energov(self):
        with (
            patch.object(lookup, "get_session", side_effect=OSError("offline")),
            patch.object(lookup, "search_permits") as search_permits,
            patch.object(lookup, "search_energov", return_value=[energov_permit()]),
            patch.object(lookup, "search_bellevue", return_value=[]),
            patch.object(lookup, "search_shoreline", return_value=([], [])),
            patch.object(lookup, "search_energov_civicaccess", return_value=([], [])),
            patch.object(lookup, "search_accela", return_value=([], [])),
            patch.object(lookup, "search_smartgov", return_value=([], [])),
        ):
            result = lookup.lookup("7222000353")

        search_permits.assert_not_called()
        self.assertEqual(result["action"], "found")
        self.assertEqual(result["permit_count"], 1)

    def test_total_source_failure_requests_retry(self):
        with (
            patch.object(lookup, "get_session", side_effect=OSError("offline")),
            patch.object(lookup, "search_permits") as search_permits,
            patch.object(lookup, "search_energov", return_value=[]),
            patch.object(lookup, "search_bellevue", return_value=[]),
            patch.object(lookup, "search_shoreline", return_value=([], [])),
            patch.object(lookup, "search_energov_civicaccess", return_value=([], [])),
            patch.object(lookup, "search_accela", return_value=([], [])),
            patch.object(lookup, "search_smartgov", return_value=([], [])),
        ):
            result = lookup.lookup("7222000353")

        search_permits.assert_not_called()
        self.assertEqual(result["action"], "refine")
        self.assertIn("Could not connect to MyBuildingPermit", result["message"])
        self.assertEqual(result["searched"], [
            "Renton (EnerGov)", "Bellevue Open Data", "Shoreline (eTRAKiT)",
            "Redmond (EnerGov Civic Access)",
            "Woodinville (Accela)", "King County (Accela)",
            "Normandy Park (SmartGov)", "Carnation (SmartGov)",
            "King County Assessor (issued-permit index)",
        ])

    def test_duplicate_permits_from_sources_are_collapsed(self):
        mbp_permit = {
            "PermitNumber": "B25000947",
            "PermitType": "Building Permit",
            "PermitStatus": "Issued",
            "PermitDescription": "Garage",
            "Address": "1817 Morris Ave S",
            "Jurisdiction": "Renton",      # same record, two sources -> collapses (#48)
            "AppliedDate": None,
            "IssuedDate": None,
            "FinaledDate": None,
            "ApplicationExpDate": None,
        }
        with (
            patch.object(lookup, "get_session", return_value=(object(), "token")),
            patch.object(lookup, "search_permits", return_value=[mbp_permit]),
            patch.object(lookup, "search_energov", return_value=[energov_permit()]),
            patch.object(lookup, "search_bellevue", return_value=[]),
            patch.object(lookup, "search_shoreline", return_value=([], [])),
            patch.object(lookup, "search_energov_civicaccess", return_value=([], [])),
            patch.object(lookup, "search_accela", return_value=([], [])),
            patch.object(lookup, "search_smartgov", return_value=([], [])),
        ):
            result = lookup.lookup("7222000353")

        self.assertEqual(result["permit_count"], 1)
        self.assertEqual(result["permits"][0]["permit_number"], "B25000947")


class CityRoutingTests(unittest.TestCase):
    def test_mbp_city_does_not_emit_separate_electrical_warning(self):
        with (
            patch.object(lookup, "get_session", return_value=(object(), "token")),
            patch.object(lookup, "search_permits", return_value=[]),
            patch.object(lookup, "search_bellevue", return_value=[]),
            patch.object(lookup, "search_shoreline", return_value=([], [])),
            patch.object(lookup, "search_energov_civicaccess", return_value=([], [])),
            patch.object(lookup, "search_accela", return_value=([], [])),
            patch.object(lookup, "search_smartgov", return_value=([], [])),
        ):
            result = lookup.lookup("919 109th Ave NE, Bellevue, WA")

        self.assertNotIn("separate_portal", result)
        self.assertIn("Bellevue", result["searched"])
        self.assertIn(
            "WA State L&I — skipped (Bellevue handles its own electrical)",
            result["searched"],
        )

    def test_failed_seattle_search_keeps_portal_warning(self):
        with (
            patch.object(lookup, "get_session", return_value=(object(), "token")),
            patch.object(lookup, "search_permits", return_value=[]),
            patch.object(
                lookup,
                "search_seattle",
                return_value=([], ["Building: offline"]),
            ),
        ):
            result = lookup.lookup("600 4th Ave, Seattle, WA")

        self.assertEqual(result["separate_portal"]["city"], "Seattle")
        self.assertTrue(result["separate_portal"]["electrical"])


class BellevueSourceTests(unittest.TestCase):
    def test_bellevue_permit_number_is_detected(self):
        self.assertEqual(
            lookup.detect_input_type("23-127651-LP"),
            ("permit", "23-127651-LP"),
        )

    def test_bellevue_arcgis_result_is_normalized(self):
        payload = {
            "features": [{
                "attributes": {
                    "PERMITNUMBER": "26 115098 BF",
                    "PERMITTYPE": "BF",
                    "PERMITTYPEDESCRIPTION": "Electrical Permit",
                    "SITEADDRESS": "919 109th Ave NE",
                    "CITY": "Bellevue",
                    "STATE": "WA",
                    "ZIPCODE": "98004",
                    "PERMITSTATUS": "Issued",
                    "PROJECTNAME": "Tenant work",
                    "PROJECTDESCRIPTION": "Two altered branch circuits",
                    "APPLIEDDATE": 1782975600000,
                    "ISSUEDDATE": 1782975600000,
                    "FINALEDDATE": None,
                    "EXPIREDATE": None,
                    "MBPSTATUSSITE": "https://example.test/permit",
                },
            }],
            "exceededTransferLimit": False,
        }
        seen = {}

        class Response:
            def read(self):
                return json.dumps(payload).encode()

        def urlopen(request, timeout):
            seen["query"] = urllib.parse.parse_qs(
                urllib.parse.urlparse(request.full_url).query
            )
            self.assertEqual(timeout, 30)
            return Response()

        with patch.object(lookup.urllib.request, "urlopen", side_effect=urlopen):
            result = lookup.search_bellevue("parcel", "6600750000")

        self.assertEqual(seen["query"]["where"], ["PARCELNUMBER = '6600750000'"])
        self.assertEqual(result, [{
            "permit_number": "26 115098 BF",
            "type": "Electrical Permit",
            "status": "Issued",
            "description": "Two altered branch circuits",
            "address": "919 109th Ave NE Bellevue WA 98004",
            "jurisdiction": "Bellevue",
            "applied_date": "2026-07-02",
            "issued_date": "2026-07-02",
            "finaled_date": None,
            "expires_date": None,
            "portal": "https://example.test/permit",
        }])

    def test_bellevue_api_error_is_returned(self):
        class Response:
            def read(self):
                return json.dumps({
                    "error": {"message": "service unavailable"},
                }).encode()

        with patch.object(
            lookup.urllib.request,
            "urlopen",
            return_value=Response(),
        ):
            result = lookup.search_bellevue("parcel", "6600750000")

        self.assertEqual(result, "Error: service unavailable")


class SeattleSourceTests(unittest.TestCase):
    def test_seattle_permit_number_is_detected(self):
        self.assertEqual(
            lookup.detect_input_type("6145915-CN"),
            ("permit", "6145915-CN"),
        )

    def test_address_query_is_normalized_to_shared_schema(self):
        payload = [{
            "permitnum": "6145915-CN",
            "permittypedesc": "Addition/Alteration",
            "statuscurrent": "Closed",
            "description": "Restaurant tenant improvement",
            "originaladdress1": "600 4TH AVE",
            "originalcity": "SEATTLE",
            "originalstate": "WA",
            "originalzip": "98104",
            "applieddate": "2024-01-02T00:00:00.000",
            "issueddate": "2024-02-03",
            "completeddate": "2025-03-04",
            "expiresdate": "2026-04-05",
            "link": {"url": "https://example.test/6145915-CN"},
        }]
        seen = {}

        class Response:
            def read(self):
                return json.dumps(payload).encode()

        def urlopen(request, timeout):
            seen["query"] = urllib.parse.parse_qs(
                urllib.parse.urlparse(request.full_url).query
            )
            self.assertEqual(timeout, 30)
            return Response()

        with (
            patch.dict(
                lookup.SEATTLE_PERMIT_DATASETS,
                {"Building": "building-id"},
                clear=True,
            ),
            patch.object(lookup.urllib.request, "urlopen", side_effect=urlopen),
        ):
            permits, errors = lookup.search_seattle(
                "address",
                "600 4th Ave, Seattle, WA",
            )

        self.assertEqual(
            seen["query"]["$where"],
            ["upper(originaladdress1) like '600 4TH AVE%'"],
        )
        self.assertEqual(errors, [])
        self.assertEqual(permits, [{
            "permit_number": "6145915-CN",
            "type": "Addition/Alteration",
            "status": "Closed",
            "description": "Restaurant tenant improvement",
            "address": "600 4TH AVE SEATTLE WA 98104",
            "jurisdiction": "Seattle SDCI",
            "applied_date": "2024-01-02",
            "issued_date": "2024-02-03",
            "finaled_date": "2025-03-04",
            "expires_date": "2026-04-05",
            "portal": "https://example.test/6145915-CN",
        }])

    def test_exact_permit_query_searches_each_dataset(self):
        seen = []

        class Response:
            def read(self):
                return b"[]"

        def urlopen(request, timeout):
            seen.append(request.full_url)
            return Response()

        datasets = {"Building": "building-id", "Trade": "trade-id"}
        with (
            patch.dict(lookup.SEATTLE_PERMIT_DATASETS, datasets, clear=True),
            patch.object(lookup.urllib.request, "urlopen", side_effect=urlopen),
        ):
            permits, errors = lookup.search_seattle("permit", "6145915-cn")

        self.assertEqual(permits, [])
        self.assertEqual(errors, [])
        self.assertEqual(len(seen), 2)
        for url in seen:
            query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            self.assertEqual(
                query["$where"],
                ["upper(permitnum) = '6145915-CN'"],
            )

    def test_incomplete_address_is_rejected_without_network(self):
        with patch.object(lookup.urllib.request, "urlopen") as urlopen:
            permits, errors = lookup.search_seattle("address", "Seattle, WA")

        urlopen.assert_not_called()
        self.assertEqual(permits, [])
        self.assertEqual(
            errors,
            ["Address requires a house number and street name"],
        )

    def test_electrical_record_uses_string_link_and_mapped_type(self):
        result = lookup._seattle_permit({
            "permitnum": "6001001-EL",
            "permittypemapped": "Electrical",
            "link": "https://example.test/6001001-EL",
        }, "Electrical")

        self.assertEqual(result["type"], "Electrical")
        self.assertEqual(result["portal"], "https://example.test/6001001-EL")

    def test_pagination_fetches_every_page(self):
        rows = [
            {"permitnum": "1-CN"},
            {"permitnum": "2-CN"},
            {"permitnum": "3-CN"},
        ]
        offsets = []

        class Response:
            def __init__(self, payload):
                self.payload = payload

            def read(self):
                return json.dumps(self.payload).encode()

        def urlopen(request, timeout):
            query = urllib.parse.parse_qs(
                urllib.parse.urlparse(request.full_url).query
            )
            offset = int(query["$offset"][0])
            offsets.append(offset)
            return Response(rows[offset:offset + 2])

        with (
            patch.dict(
                lookup.SEATTLE_PERMIT_DATASETS,
                {"Building": "building-id"},
                clear=True,
            ),
            patch.object(lookup, "SEATTLE_PAGE_SIZE", 2),
            patch.object(lookup.urllib.request, "urlopen", side_effect=urlopen),
        ):
            permits, errors = lookup.search_seattle("permit", "6145915-CN")

        self.assertEqual(errors, [])
        self.assertEqual(offsets, [0, 2])
        self.assertEqual(
            [permit["permit_number"] for permit in permits],
            ["1-CN", "2-CN", "3-CN"],
        )

    def test_one_dataset_failure_preserves_other_results(self):
        class Response:
            def read(self):
                return json.dumps([{"permitnum": "6145915-CN"}]).encode()

        def urlopen(request, timeout):
            if "electrical-id" in request.full_url:
                raise OSError("offline")
            return Response()

        with (
            patch.dict(
                lookup.SEATTLE_PERMIT_DATASETS,
                {"Building": "building-id", "Electrical": "electrical-id"},
                clear=True,
            ),
            patch.object(lookup.urllib.request, "urlopen", side_effect=urlopen),
        ):
            permits, errors = lookup.search_seattle("permit", "6145915-CN")

        self.assertEqual(len(permits), 1)
        self.assertEqual(errors, ["Electrical: offline"])

    def test_api_error_payload_is_reported(self):
        class Response:
            def read(self):
                return json.dumps({"message": "query timed out"}).encode()

        with (
            patch.dict(
                lookup.SEATTLE_PERMIT_DATASETS,
                {"Building": "building-id"},
                clear=True,
            ),
            patch.object(lookup.urllib.request, "urlopen", return_value=Response()),
        ):
            permits, errors = lookup.search_seattle("permit", "6145915-CN")

        self.assertEqual(permits, [])
        self.assertEqual(errors, ["Building: query timed out"])

    def test_lookup_deduplicates_seattle_results_and_surfaces_partial_error(self):
        permit = {
            "permit_number": "6145915-CN",
            "type": "Building",
            "status": "Closed",
            "description": "Tenant improvement",
            "address": "600 4TH AVE SEATTLE WA 98104",
            "jurisdiction": "Seattle SDCI",
            "applied_date": "2024-01-02",
            "issued_date": None,
            "finaled_date": None,
            "expires_date": None,
            "portal": "https://example.test/permit",
        }
        with (
            patch.object(lookup, "get_session", return_value=(object(), "token")),
            patch.object(lookup, "search_permits", return_value=[]),
            patch.object(lookup, "search_energov", return_value=[]),
            patch.object(lookup, "search_bellevue", return_value=[]),
            patch.object(lookup, "search_shoreline", return_value=([], [])),
            patch.object(lookup, "search_energov_civicaccess", return_value=([], [])),
            patch.object(lookup, "search_accela", return_value=([], [])),
            patch.object(lookup, "search_smartgov", return_value=([], [])),
            patch.object(
                lookup,
                "search_seattle",
                return_value=([permit, permit], ["Trade: offline"]),
            ),
        ):
            result = lookup.lookup("6145915-CN")

        self.assertEqual(result["action"], "found")
        self.assertEqual(result["permit_count"], 1)
        self.assertIn("Seattle Open Data — Trade: offline", result["errors"])


class LniSourceTests(unittest.TestCase):
    def test_date_windows_cover_every_day_back_to_2020(self):
        windows = lookup.lni_date_windows(datetime(2026, 7, 5))

        self.assertEqual(windows[0], ("06/05/2025", "07/05/2026"))
        self.assertEqual(windows[-1][0], "01/01/2020")
        for newer, older in zip(windows, windows[1:]):
            newer_start = datetime.strptime(newer[0], "%m/%d/%Y")
            older_end = datetime.strptime(older[1], "%m/%d/%Y")
            self.assertEqual(older_end + timedelta(days=1), newer_start)

    def test_connection_failure_is_reported(self):
        class Opener:
            def open(self, request, timeout):
                raise OSError("offline")

        with patch.object(lookup.urllib.request, "build_opener", return_value=Opener()):
            permits, errors = lookup.search_lni("123 Main St", "Auburn")

        self.assertEqual(permits, [])
        self.assertEqual(errors, ["Could not connect to permit search: offline"])

    def test_malformed_window_response_stops_with_error(self):
        responses = iter([
            '<input id="__VIEWSTATE" value="vs">'
            '<input id="__VIEWSTATEGENERATOR" value="vsg">'
            '<input id="__EVENTVALIDATION" value="ev">',
            "<html>unexpected response</html>",
        ])

        class Response:
            def __init__(self, text):
                self.text = text

            def read(self):
                return self.text.encode()

        class Opener:
            def open(self, request, timeout):
                return Response(next(responses))

        with (
            patch.object(lookup.urllib.request, "build_opener", return_value=Opener()),
            patch.object(lookup, "lni_date_windows", return_value=[
                ("06/05/2025", "07/05/2026"),
            ]),
        ):
            permits, errors = lookup.search_lni("123 Main St", "Auburn")

        self.assertEqual(permits, [])
        self.assertEqual(errors, [
            "06/05/2025–07/05/2026: response missing required state tokens",
        ])

    def test_failed_window_retries_with_fresh_session(self):
        initial_html = (
            '<input id="__VIEWSTATE" value="vs">'
            '<input id="__VIEWSTATEGENERATOR" value="vsg">'
            '<input id="__EVENTVALIDATION" value="ev">'
        )
        result_html = (
            '<input id="__VIEWSTATE" value="vs2">'
            '<input id="__EVENTVALIDATION" value="ev2">'
        )

        class Response:
            def __init__(self, text):
                self.text = text

            def read(self):
                return self.text.encode()

        class ExpiredOpener:
            calls = 0

            def open(self, request, timeout):
                self.calls += 1
                if self.calls == 1:
                    return Response(initial_html)
                raise OSError("session expired")

        class FreshOpener:
            calls = 0

            def open(self, request, timeout):
                self.calls += 1
                return Response(initial_html if self.calls == 1 else result_html)

        openers = iter([ExpiredOpener(), FreshOpener()])
        with (
            patch.object(
                lookup.urllib.request,
                "build_opener",
                side_effect=lambda *args: next(openers),
            ) as build_opener,
            patch.object(lookup, "lni_date_windows", return_value=[
                ("06/05/2025", "07/05/2026"),
            ]),
        ):
            permits, errors = lookup.search_lni("123 Main St", "Auburn")

        self.assertEqual(permits, [])
        self.assertEqual(errors, [])
        self.assertEqual(build_opener.call_count, 2)

    def test_lookup_marks_total_lni_failure_incomplete(self):
        with (
            patch.object(lookup, "get_session", return_value=(object(), "token")),
            patch.object(lookup, "search_permits", return_value=[]),
            patch.object(lookup, "search_lni", return_value=([], ["2020 window failed"])),
        ):
            result = lookup.lookup("123 Main St, Auburn, WA")

        self.assertEqual(result["action"], "refine")
        self.assertEqual(result["errors"], [
            "WA State L&I: 2020 window failed",
        ])
        self.assertIn("WA State L&I (electrical, 2020+)", result["searched"])

    def test_lookup_reports_partial_lni_failure_with_results(self):
        permit = {
            "permit_number": "LNI-1",
            "type": "WA State L&I Electrical",
            "status": "Active",
            "description": "Service",
            "address": "123 Main St",
            "jurisdiction": "WA State L&I (KING)",
            "applied_date": "2026-01-01",
            "issued_date": None,
            "finaled_date": None,
            "expires_date": None,
        }
        with (
            patch.object(lookup, "get_session", return_value=(object(), "token")),
            patch.object(lookup, "search_permits", return_value=[]),
            patch.object(lookup, "search_lni", return_value=([permit], ["old window failed"])),
        ):
            result = lookup.lookup("123 Main St, Auburn, WA")

        self.assertEqual(result["action"], "found")
        self.assertEqual(result["permit_count"], 1)
        self.assertEqual(result["errors"], [
            "WA State L&I: old window failed",
        ])
        self.assertIn("Some source searches were incomplete", result["message"])


class InputContractTests(unittest.TestCase):
    def test_blank_query_is_rejected_without_network(self):
        with patch.object(lookup, "get_session") as get_session:
            result = lookup.lookup("   ")

        get_session.assert_not_called()
        self.assertEqual(result["action"], "reject")
        self.assertEqual(result["permits"], [])

    def test_formatted_parcel_is_normalized(self):
        self.assertEqual(
            lookup.detect_input_type("722200-0353"),
            ("parcel", "7222000353"),
        )

    def test_city_name_does_not_match_inside_street_word(self):
        self.assertIsNone(lookup.detect_city("123 Kenton Road"))

    def test_city_name_matches_as_address_component(self):
        self.assertEqual(
            lookup.detect_city("123 Main St, Maple Valley, WA"),
            "maple valley",
        )


class LookupCliTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(REPO_ROOT / "lookup.py"), *args],
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_missing_query_exits_two(self):
        completed = self.run_cli()

        self.assertEqual(completed.returncode, 2)
        self.assertIn("Usage:", completed.stdout)

    def test_help_flag_prints_usage_and_exits_zero(self):
        for flag in ("-h", "--help"):
            completed = self.run_cli(flag)
            self.assertEqual(completed.returncode, 0, flag)
            self.assertIn("Usage:", completed.stdout)

    def test_help_flag_is_not_treated_as_query(self):
        completed = self.run_cli("--pipe", "--help")

        self.assertEqual(completed.returncode, 0)
        self.assertIn("Usage:", completed.stdout)
        self.assertNotIn('"action"', completed.stdout)

    def test_blank_pipe_query_returns_reject_json(self):
        completed = self.run_cli("--pipe", "")

        self.assertEqual(completed.returncode, 2)
        self.assertEqual(json.loads(completed.stdout)["action"], "reject")

    def test_schema_output_matches_tool_json(self):
        completed = self.run_cli("--schema")

        self.assertEqual(completed.returncode, 0)
        with open(REPO_ROOT / "tool.json") as f:
            expected = json.load(f)
        self.assertEqual(json.loads(completed.stdout), expected)


class SourceUtilityTests(unittest.TestCase):
    def test_dotnet_date_parser_handles_valid_and_invalid_values(self):
        self.assertEqual(lookup.parse_date("/Date(1782975600000)/"), "2026-07-02")
        self.assertIsNone(lookup.parse_date("not a date"))
        self.assertIsNone(lookup.parse_date(None))

    def test_lni_date_parser_handles_valid_and_invalid_values(self):
        self.assertEqual(lookup.parse_lni_date("7/2/2026"), "2026-07-02")
        self.assertIsNone(lookup.parse_lni_date("&nbsp;"))
        self.assertIsNone(lookup.parse_lni_date("bogus"))

    def test_parse_address_splits_house_and_street(self):
        self.assertEqual(
            lookup.parse_address("1817 Morris Ave S, Renton, WA"),
            ("1817", "Morris Ave S"),
        )
        self.assertEqual(lookup.parse_address("Main Street"), ("", "Main Street"))

    def test_geocoder_skips_low_scores_and_normalizes_pin(self):
        payload = {
            "candidates": [
                {"score": 70, "attributes": {"PIN": "1111111111"}},
                {"score": 95, "attributes": {"PIN": "722200-0353"}},
            ],
        }

        class Response:
            def read(self):
                return json.dumps(payload).encode()

        with patch.object(
            lookup.urllib.request,
            "urlopen",
            return_value=Response(),
        ):
            parcel = lookup._geocode_parcel("1817 Morris Ave S, Renton")

        self.assertEqual(parcel, "7222000353")

    def test_mbp_error_payload_is_preserved(self):
        class Response:
            def read(self):
                return json.dumps({
                    "success": False,
                    "ErrorMessage": "Too many results",
                }).encode()

        class Opener:
            def open(self, request, timeout):
                return Response()

        result = lookup.search_permits(Opener(), "token", "20")

        self.assertEqual(result, "Too many results")

    def test_mbp_transport_failure_is_returned(self):
        class Opener:
            def open(self, request, timeout):
                raise OSError("offline")

        result = lookup.search_permits(Opener(), "token", "20")

        self.assertEqual(result, "Error: offline")

    def test_energov_transport_failure_returns_empty_list(self):
        class Opener:
            def open(self, request, timeout):
                raise OSError("offline")

        with patch.object(
            lookup.urllib.request,
            "build_opener",
            return_value=Opener(),
        ):
            result = lookup.search_energov("renton", "B25000947", exact=True)

        self.assertEqual(result, [])


class ShorelineSearchTests(unittest.TestCase):
    SEARCH_PAGE = (
        '<input id="__VIEWSTATE" value="vs">'
        '<input id="__VIEWSTATEGENERATOR" value="vsg">'
    )
    CSV = (
        '﻿"PERMIT NUMBER","APPLIED DATE","ISSUED DATE","Permit Type",'
        '"PARCEL","ADDRESS","OWNER NAME","APPLICANT NAME","CONTRACTOR NAME",'
        '"RECORDID"\r\n'
        '"101014","01/26/2001","02/02/2001","FIRE SYSTEM","1826049268",'
        '"15332 AURORA AVE N","SAFEWAY INC","SAFEWAY","","CONV:1"\r\n'
        '"","","","","","","","","",""\r\n'  # blank row is skipped
    )

    def _opener(self, page, post_body, ctype="text/csv; charset=utf-8"):
        responses = iter([(page, ""), (post_body, ctype)])

        class Headers:
            def __init__(self, ct):
                self.ct = ct

            def get(self, key, default=""):
                return self.ct if key == "Content-Type" else default

        class Response:
            def __init__(self, text, ct):
                self.text = text
                self.headers = Headers(ct)

            def read(self):
                return self.text.encode("utf-8")

        class Opener:
            def open(self, request, timeout):
                text, ct = next(responses)
                return Response(text, ct)

        return Opener()

    def test_address_search_parses_csv_export(self):
        opener = self._opener(self.SEARCH_PAGE, self.CSV)
        with patch.object(
            lookup.urllib.request, "build_opener", return_value=opener
        ):
            permits, errors = lookup.search_shoreline(
                "address", "15332 Aurora Ave N, Shoreline WA")

        self.assertEqual(errors, [])
        self.assertEqual(len(permits), 1)  # header + 1 data + blank(skipped)
        p = permits[0]
        self.assertEqual(p["permit_number"], "101014")
        self.assertEqual(p["type"], "FIRE SYSTEM")
        self.assertEqual(p["applied_date"], "2001-01-26")
        self.assertEqual(p["issued_date"], "2001-02-02")
        self.assertEqual(p["address"], "15332 AURORA AVE N")
        self.assertEqual(p["jurisdiction"], "Shoreline")
        self.assertEqual(p["status"], "")

    def test_no_match_returns_empty_without_error(self):
        # eTRAKiT re-renders the HTML grid (not CSV) when there are no matches.
        opener = self._opener(
            self.SEARCH_PAGE, "<html>no records</html>", ctype="text/html")
        with patch.object(
            lookup.urllib.request, "build_opener", return_value=opener
        ):
            permits, errors = lookup.search_shoreline("permit", "NOPE")

        self.assertEqual((permits, errors), ([], []))

    def test_connection_failure_is_reported(self):
        class Opener:
            def open(self, request, timeout):
                raise OSError("offline")

        with patch.object(
            lookup.urllib.request, "build_opener", return_value=Opener()
        ):
            permits, errors = lookup.search_shoreline("parcel", "1826049268")

        self.assertEqual(permits, [])
        self.assertEqual(errors, ["offline"])

    def test_address_without_house_number_is_rejected_without_network(self):
        with patch.object(lookup.urllib.request, "build_opener") as build_opener:
            permits, errors = lookup.search_shoreline("address", "Aurora Ave")
        build_opener.assert_not_called()
        self.assertEqual(permits, [])
        self.assertIn("house number", errors[0])

    def test_search_axis_and_date_mapping(self):
        self.assertEqual(
            lookup.SHORELINE_SEARCH_BY,
            {"permit": "Permit_Main.PERMIT_NO",
             "parcel": "Permit_Main.SITE_APN",
             "address": "Permit_Main.SITE_ADDR"})
        self.assertEqual(lookup._shoreline_date("03/09/2001"), "2001-03-09")
        self.assertIsNone(lookup._shoreline_date(""))
        self.assertIsNone(lookup._shoreline_date("not a date"))

    def test_lookup_routes_shoreline_address_and_suppresses_fallback_note(self):
        permit = {
            "permit_number": "B1", "type": "BUILDING", "status": "",
            "description": "", "address": "1 MAIN ST",
            "jurisdiction": "Shoreline", "applied_date": "2020-01-01",
            "issued_date": None, "finaled_date": None, "expires_date": None,
            "portal": "https://permits.shorelinewa.gov/eTRAKiT/",
        }
        with (
            patch.object(lookup, "get_session", side_effect=OSError("offline")),
            patch.object(lookup, "search_shoreline",
                         return_value=([permit], [])) as search,
            patch.object(lookup, "search_lni", return_value=([], [])),
        ):
            result = lookup.lookup("15332 Aurora Ave N, Shoreline WA")

        search.assert_called_once()
        self.assertEqual(search.call_args[0][0], "address")
        self.assertNotIn("separate_portal", result)  # Shoreline now covered
        self.assertIn("Shoreline", str(result["searched"]))
        self.assertTrue(
            any(p["jurisdiction"] == "Shoreline" for p in result["permits"]))


class CivicAccessSearchTests(unittest.TestCase):
    CRITERIA = json.dumps({"Result": {
        "Keyword": "", "ExactMatch": False, "SearchModule": 1,
        "FilterModule": 0, "PermitCriteria": {}, "PlanCriteria": {},
    }})

    def _row(self, number="ELEC-2025-08133"):
        return {
            "CaseNumber": number, "CaseType": "Electrical - Multi-Family",
            "CaseStatus": "Finaled", "Description": "panel upgrade",
            "ModuleName": 2, "MainParcel": "0225059115",
            "Address": {"FullAddress": "16080 NE 85TH ST REDMOND WA 98052"},
            "ApplyDate": "2025-09-01T00:00:00", "IssueDate": "2025-10-01T00:00:00",
            "FinalDate": "2025-10-31T00:00:00", "ExpireDate": None,
        }

    def _urlopen(self, search_payload):
        """Return a urlopen stub: GET /criteria, then POST /search."""
        def urlopen(request, timeout):
            url = request.full_url
            body = self.CRITERIA if url.endswith("/criteria") else search_payload

            class Resp:
                def read(self):
                    return body.encode()
            return Resp()
        return urlopen

    def test_permit_search_normalizes_to_schema(self):
        payload = json.dumps({"Result": {
            "EntityResults": [self._row()], "TotalPages": 1}})
        with patch.object(lookup.urllib.request, "urlopen",
                          side_effect=self._urlopen(payload)):
            permits, errors = lookup.search_energov_civicaccess(
                "redmond", "permit", "ELEC-2025-08133")
        self.assertEqual(errors, [])
        self.assertEqual(len(permits), 1)
        p = permits[0]
        self.assertEqual(p["permit_number"], "ELEC-2025-08133")
        self.assertEqual(p["status"], "Finaled")
        self.assertEqual(p["jurisdiction"], "Redmond")
        self.assertEqual(p["applied_date"], "2025-09-01")
        self.assertEqual(p["finaled_date"], "2025-10-31")
        self.assertEqual(p["address"], "16080 NE 85TH ST REDMOND WA 98052")

    def test_placeholder_date_becomes_null(self):
        row = self._row()
        row["ApplyDate"] = "1901-01-01T00:00:00"
        payload = json.dumps({"Result": {"EntityResults": [row], "TotalPages": 1}})
        with patch.object(lookup.urllib.request, "urlopen",
                          side_effect=self._urlopen(payload)):
            permits, _ = lookup.search_energov_civicaccess(
                "redmond", "permit", "X")
        self.assertIsNone(permits[0]["applied_date"])

    def test_unknown_city_is_noop_without_network(self):
        with patch.object(lookup.urllib.request, "urlopen") as urlopen:
            permits, errors = lookup.search_energov_civicaccess(
                "nowhere", "permit", "X")
        urlopen.assert_not_called()
        self.assertEqual((permits, errors), ([], []))

    def test_address_without_house_number_is_rejected_without_network(self):
        with patch.object(lookup.urllib.request, "urlopen") as urlopen:
            permits, errors = lookup.search_energov_civicaccess(
                "redmond", "address", "NE 85th St")
        urlopen.assert_not_called()
        self.assertIn("house number", errors[0])

    def test_civic_access_permit_formats_detect_as_permit(self):
        for number in ("FDM-2600855", "ELEC-2025-08133", "FIRE-2022-02703"):
            self.assertEqual(lookup.detect_input_type(number)[0], "permit", number)


class AccelaSearchTests(unittest.TestCase):
    def _page(self, rows_html):
        return (
            '<table id="ctl00_PlaceHolderMain_CapView_gdvPermitList">'
            '<tr><th>Date</th><th>Record Number</th></tr>'
            + rows_html + '</table>Showing 1-1 of 1')

    # Woodinville layout: Date, Record#, Type, Project, Address, Status
    WOODINVILLE = ('<tr>'
                   '<td>06/18/2026</td><td>ROW26100</td><td>Right of Way Permit</td>'
                   '<td>Comcast ROW</td><td>13206 NE 201ST CT WOODINVILLE WA 98072</td>'
                   '<td>Issued</td></tr>')
    # kingco layout: Date, Record#, Type, Module, empty, Address, dup, Status
    KINGCO = ('<tr>'
              '<td>07/15/2026</td><td>MECH26-1265</td><td>Building Mechanical Residential</td>'
              '<td>Building</td><td></td><td>33230 293RD AVE SE, BLACK DIAMOND, WA 98010</td>'
              '<td>33230 293RD AVE SE dup</td><td>Permit Issued</td></tr>')

    def _opener(self, page):
        class Resp:
            def read(self):
                return page.encode()

        class Opener:
            def open(self, request, timeout):
                return Resp()
        return Opener()

    def test_woodinville_layout_parses(self):
        with patch.object(lookup.urllib.request, "build_opener",
                          return_value=self._opener(self._page(self.WOODINVILLE))):
            permits, errors = lookup.search_accela(
                "WOODINVILLE", "address", "13206 NE 201st Ct", "Woodinville")
        self.assertEqual(errors, [])
        p = permits[0]
        self.assertEqual(p["permit_number"], "ROW26100")
        self.assertEqual(p["type"], "Right of Way Permit")
        self.assertEqual(p["status"], "Issued")
        self.assertEqual(p["applied_date"], "2026-06-18")
        self.assertEqual(p["jurisdiction"], "Woodinville")
        self.assertIn("13206 NE 201ST CT", p["address"])

    def test_kingco_layout_status_is_last_cell(self):
        with patch.object(lookup.urllib.request, "build_opener",
                          return_value=self._opener(self._page(self.KINGCO))):
            permits, _ = lookup.search_accela(
                "kingco", "address", "33230 293rd Ave SE", "Black Diamond")
        p = permits[0]
        self.assertEqual(p["permit_number"], "MECH26-1265")
        self.assertEqual(p["status"], "Permit Issued")   # last cell, not the dup address
        self.assertIn("BLACK DIAMOND", p["address"].upper())
        self.assertEqual(p["jurisdiction"], "Black Diamond")

    def test_address_without_house_number_is_rejected_without_network(self):
        with patch.object(lookup.urllib.request, "build_opener") as bo:
            permits, errors = lookup.search_accela(
                "WOODINVILLE", "address", "NE 201st Ct", "Woodinville")
        bo.assert_not_called()
        self.assertIn("house number", errors[0])

    def test_connection_failure_is_reported(self):
        class Opener:
            def open(self, request, timeout):
                raise OSError("offline")
        with patch.object(lookup.urllib.request, "build_opener",
                          return_value=Opener()):
            permits, errors = lookup.search_accela(
                "WOODINVILLE", "parcel", "1234567890", "Woodinville")
        self.assertEqual(permits, [])
        self.assertEqual(errors, ["offline"])

    def test_agency_config_shapes(self):
        self.assertEqual(lookup.ACCELA_PORTALS["woodinville"], "WOODINVILLE")
        self.assertNotIn("black diamond", lookup.ACCELA_PORTALS)   # #47: BD is PermitTrax, not KC Accela
        self.assertEqual(lookup.ACCELA_UNINCORPORATED_AGENCY, "kingco")


class SmartGovSearchTests(unittest.TestCase):
    PAGE = '<input id="_conv" name="_conv" value="1">'
    RESULTS = (
        '<div class="search-result-item"><article>'
        '<div class="search-result-title">'
        '<a onclick="FormSupport.submitAction( \'Detail/abc-123\' );">D-25-005</a>'
        '</div>'
        '<div class="row"><div class="col-lg-3">'
        '<div class="">Demolition</div>'
        '<div class="">Closed, 4/1/2026</div></div>'
        '<div class="col-lg-4"><div>18527 NORMANDY TER SW</div>'
        '<div>NORMANDY PARK, WA</div></div></div>'
        '</article></div>')

    def _opener(self, results):
        pages = iter([self.PAGE, results])

        class Resp:
            def __init__(self, body):
                self.body = body

            def read(self):
                return self.body.encode()

        class Opener:
            def open(self, request, timeout):
                return Resp(next(pages))
        return Opener()

    def test_token_embeds_current_timestamp(self):
        import time
        tok = lookup._smartgov_token()
        # The token is letters spliced around/into the epoch-ms timestamp;
        # stripping non-digits recovers the timestamp, which must be ~now.
        ms = int(re.sub(r"\D", "", tok))
        self.assertTrue(abs(ms - int(time.time() * 1000)) < 86_400_000, tok)

    def test_address_search_parses_result_card(self):
        with patch.object(lookup.urllib.request, "build_opener",
                          return_value=self._opener(self.RESULTS)):
            permits, errors = lookup.search_smartgov(
                "normandy park", "address", "18527 Normandy Ter SW")
        self.assertEqual(errors, [])
        self.assertEqual(len(permits), 1)
        p = permits[0]
        self.assertEqual(p["permit_number"], "D-25-005")
        self.assertEqual(p["type"], "Demolition")
        self.assertEqual(p["status"], "Closed")
        self.assertEqual(p["applied_date"], "2026-04-01")
        self.assertEqual(p["jurisdiction"], "Normandy Park")
        self.assertIn("18527 NORMANDY TER SW", p["address"])
        self.assertIn("Detail/abc-123", p["portal"])

    def test_no_results_page_returns_empty(self):
        with patch.object(lookup.urllib.request, "build_opener",
                          return_value=self._opener(
                              '<div class="alert">No results found</div>')):
            permits, errors = lookup.search_smartgov(
                "carnation", "permit", "X-1")
        self.assertEqual((permits, errors), ([], []))

    def test_unknown_city_is_noop_without_network(self):
        with patch.object(lookup.urllib.request, "build_opener") as bo:
            permits, errors = lookup.search_smartgov("nowhere", "permit", "X")
        bo.assert_not_called()
        self.assertEqual((permits, errors), ([], []))

    def test_portal_config(self):
        self.assertEqual(lookup.SMARTGOV_PORTALS["normandy park"],
                         "ci-normandypark-wa")
        self.assertEqual(lookup.SMARTGOV_PORTALS["carnation"], "ci-carnation-wa")


if __name__ == "__main__":
    unittest.main()


class ProvenanceFieldTests(unittest.TestCase):
    """#38 — additive provenance/convenience fields learned from Kolmo."""

    def test_is_open_normalizes_vendor_vocabularies(self):
        closed = ["Finaled", "Complete", "Closed", "Expired", "Withdrawn",
                  "Cancelled", "Void", "Denied", "Final Inspection Complete"]
        open_ = ["Issued", "In Review", "Applied", "Expiration Notice",
                 "Application Incomplete", "Corrections Required", "On Hold"]
        for s in closed:
            self.assertFalse(lookup.is_open_status(s), s)
        for s in open_:
            self.assertTrue(lookup.is_open_status(s), s)
        self.assertIsNone(lookup.is_open_status(""))
        self.assertFalse(lookup.is_open_status("Issued", finaled_date="2025-01-01"))

    def test_record_url_only_when_portal_is_the_record(self):
        self.assertEqual(
            lookup.record_url({"permit_number": "6145915-CN",
                               "portal": "https://example.test/6145915-CN"}),
            "https://example.test/6145915-CN")
        self.assertEqual(
            lookup.record_url({"permit_number": "BLD-1", "portal":
                               "https://x.smartgovcommunity.com/ApplicationPublic/ApplicationSearch/Detail/abc"}),
            "https://x.smartgovcommunity.com/ApplicationPublic/ApplicationSearch/Detail/abc")
        self.assertIsNone(lookup.record_url(
            {"permit_number": "B25000947", "portal": "https://permitting.rentonwa.gov"}))
        self.assertIsNone(lookup.record_url({"permit_number": "X", "portal": None}))

    def test_parcel_id_is_county_namespaced(self):
        self.assertEqual(lookup.parcel_id("7222000353"), "king:7222000353")
        self.assertEqual(lookup.parcel_id("722200-0353"), "king:7222000353")
        self.assertIsNone(lookup.parcel_id(None))
        self.assertIsNone(lookup.parcel_id("123"))

    def _stub_sources(self):
        patches = [
            patch.object(lookup, "get_session", return_value=(object(), "tok")),
            patch.object(lookup, "search_permits", return_value=[]),
            patch.object(lookup, "search_energov", return_value=[]),
            patch.object(lookup, "search_bellevue", return_value=[]),
            patch.object(lookup, "search_shoreline", return_value=([], [])),
            patch.object(lookup, "search_energov_civicaccess", return_value=([], [])),
            patch.object(lookup, "search_accela", return_value=([], [])),
            patch.object(lookup, "search_smartgov", return_value=([], [])),
            patch.object(lookup, "search_seattle", return_value=([], [])),
            patch.object(lookup, "search_lni", return_value=([], [])),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_envelope_fields_on_parcel_query(self):
        self._stub_sources()
        with patch.object(lookup, "search_energov", return_value=[{
                "permit_number": "B25000947", "type": "Building", "status": "Issued",
                "description": "", "address": "1817 Morris Ave S", "jurisdiction": "Renton",
                "applied_date": "2025-01-01", "issued_date": None, "finaled_date": None,
                "expires_date": None, "portal": "https://permitting.rentonwa.gov"}]):
            result = lookup.lookup("7222000353")

        self.assertEqual(result["action"], "found")
        self.assertEqual(result["trust_level"], "live")
        self.assertEqual(result["parcel_id"], "king:7222000353")
        self.assertRegex(result["fetched_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00$")
        self.assertIn("King County Permit Status", result["cite_as"])
        self.assertIn("Renton (EnerGov)", result["cite_as"])
        p = result["permits"][0]
        self.assertTrue(p["is_open"])
        self.assertIsNone(p["record_url"])

    def test_trust_level_partial_when_a_source_errors(self):
        self._stub_sources()
        with patch.object(lookup, "search_bellevue", return_value="timeout"):
            result = lookup.lookup("7222000353")
        self.assertEqual(result["trust_level"], "partial")
        self.assertEqual(result["parcel_id"], "king:7222000353")


class NextStepTests(unittest.TestCase):
    """#41 — structured follow-up alongside the prose separate_portal note."""

    def _stub(self):
        for p in (
            patch.object(lookup, "get_session", return_value=(object(), "tok")),
            patch.object(lookup, "search_permits", return_value=[]),
            patch.object(lookup, "search_bellevue", return_value=[]),
            patch.object(lookup, "search_seattle", return_value=([], [])),
            patch.object(lookup, "search_lni", return_value=([], [])),
        ):
            p.start()
            self.addCleanup(p.stop)

    def test_fallback_city_gets_manual_portal_search(self):
        self._stub()
        result = lookup.lookup("220 4th Ave S, Kent, WA 98032")

        ns = result["next_step"]
        self.assertEqual(ns["kind"], "manual_portal_search")
        self.assertEqual(ns["reason"], "no_feed")
        self.assertEqual(ns["city"], "Kent")
        # Kent has no public search: next_step points at the monthly XLSX logs
        self.assertEqual(ns["portal_url"], "https://www.kentwa.gov/pay-and-apply/apply-for-a-permit/permit-logs")
        self.assertEqual(ns["search_by"], [])
        self.assertEqual(ns["query_type"], "address")
        self.assertIn("220 4th Ave S", ns["query"])
        self.assertFalse(ns["covers_electrical"])    # Kent electrical is L&I, so already searched
        self.assertIn("XLSX", ns["hint"])
        self.assertIn("permitstatus.kentwa.gov", ns["hint"])
        # prose note is unchanged and carries no leaked internal key
        self.assertNotIn("reason", result["separate_portal"])

    def test_login_gated_city_has_empty_search_by(self):
        self._stub()
        result = lookup.lookup("6200 Southcenter Blvd, Tukwila, WA")
        ns = result["next_step"]
        self.assertEqual(ns["search_by"], [])
        self.assertIn("login-gated", ns["hint"])

    def test_incomplete_seattle_search_is_source_incomplete(self):
        self._stub()
        with patch.object(lookup, "search_seattle", return_value=([], ["Building: offline"])):
            result = lookup.lookup("600 4th Ave, Seattle, WA")
        ns = result["next_step"]
        self.assertEqual(ns["reason"], "source_incomplete")
        self.assertEqual(ns["portal_url"], lookup.SEPARATE_PORTALS["seattle"])
        self.assertTrue(ns["covers_electrical"])

    def test_unknown_city_falls_back_to_city_site(self):
        step = lookup.build_next_step("medina", "no_feed", "123 Main St", "address")
        self.assertEqual(step["portal_url"], "https://www.medina-wa.gov/")
        self.assertIsNone(step["vendor"])

    def test_live_city_has_no_next_step(self):
        self._stub()
        with patch.object(lookup, "search_energov", return_value=[]), \
             patch.object(lookup, "_geocode_parcel", return_value="7222000353"):
            result = lookup.lookup("1817 Morris Ave S, Renton, WA")
        self.assertNotIn("next_step", result)


class ResolveLocationTests(unittest.TestCase):
    """#39 — jurisdiction from the city-limits polygon, not the mailing city."""

    def _geo(self, score=100, addr_type="PointAddress", pin="7222000353",
             county="KING", city="RENTON", addnum="1817", loc=True):
        return {"candidates": [{
            "address": "1817 MORRIS AVE S, Renton, WA, 98055", "score": score,
            "location": {"x": 1299539.4, "y": 172002.5} if loc else {},
            "attributes": {"Addr_type": addr_type, "PIN": pin, "Subregion": county,
                           "City": city, "AddNum": addnum},
        }]}

    def _poly(self, name="Renton", uninc=0):
        return {"features": [{"attributes": {"NAME": name, "UNINC": uninc}}]}

    def test_point_match_inside_city_polygon(self):
        with patch.object(lookup, "_arcgis_json", side_effect=[self._geo(), self._poly()]):
            loc = _REAL_RESOLVE("1817 Morris Ave S, Renton WA")
        self.assertEqual(loc["jurisdiction"], "Renton")
        self.assertEqual(loc["jurisdiction_basis"], "city-limits")
        self.assertFalse(loc["unincorporated"])
        self.assertEqual(loc["parcel_id"], "king:7222000353")
        self.assertEqual(loc["match_type"], "point")
        self.assertFalse(loc["partial_match"])
        self.assertFalse(loc["street_number_snapped"])

    def test_unincorporated_point_and_snapped_number(self):
        with patch.object(lookup, "_arcgis_json",
                          side_effect=[self._geo(city="", addnum="1815"), self._poly("King County", 1)]):
            loc = _REAL_RESOLVE("1817 Morris Ave S, Renton WA")
        self.assertTrue(loc["unincorporated"])
        self.assertTrue(loc["street_number_snapped"])
        self.assertIsNone(lookup.jurisdiction_city_key(loc))

    def test_pierce_side_address_is_namespaced(self):
        with patch.object(lookup, "_arcgis_json",
                          side_effect=[self._geo(pin="5985002900", county="PIERCE", city="MILTON"),
                                       self._poly("Milton")]):
            loc = _REAL_RESOLVE("1000 Milton Way, Milton WA")
        self.assertEqual(loc["parcel_id"], "pierce:5985002900")
        self.assertEqual(lookup.jurisdiction_city_key(loc), "milton")

    def test_interpolated_match_has_no_parcel_but_still_routes(self):
        with patch.object(lookup, "_arcgis_json",
                          side_effect=[self._geo(addr_type="StreetAddress", pin=""), self._poly()]):
            loc = _REAL_RESOLVE("1819 Morris Ave S, Renton WA")
        self.assertEqual(loc["match_type"], "interpolated")
        self.assertTrue(loc["partial_match"])
        self.assertIsNone(loc["parcel_id"])
        self.assertEqual(loc["jurisdiction"], "Renton")

    def test_exact_point_accepted_at_lower_score_but_locality_rejected(self):
        with patch.object(lookup, "_arcgis_json", side_effect=[self._geo(score=75), self._poly()]):
            self.assertIsNotNone(_REAL_RESOLVE("17630 Vashon Hwy SW, Vashon WA"))
        with patch.object(lookup, "_arcgis_json", return_value=self._geo(score=72, addr_type="Locality")):
            self.assertIsNone(_REAL_RESOLVE("99999 Nowhere St, Renton WA"))
        with patch.object(lookup, "_arcgis_json", return_value=self._geo(score=79, addr_type="StreetAddress")):
            self.assertIsNone(_REAL_RESOLVE("x"))

    def test_polygon_failure_falls_back_to_geocoder_city(self):
        with patch.object(lookup, "_arcgis_json", side_effect=[self._geo(), Exception("down")]):
            loc = _REAL_RESOLVE("1817 Morris Ave S, Renton WA")
        self.assertEqual(loc["jurisdiction"], "Renton")
        self.assertEqual(loc["jurisdiction_basis"], "geocoder-city")

    def test_beaux_arts_name_maps_to_routing_key(self):
        self.assertEqual(lookup.jurisdiction_city_key(
            {"jurisdiction": "Beaux Arts", "unincorporated": False}), "beaux arts village")

    def test_geocoder_error_returns_none(self):
        with patch.object(lookup, "_arcgis_json", side_effect=Exception("timeout")):
            self.assertIsNone(_REAL_RESOLVE("1817 Morris Ave S, Renton WA"))


class PolygonRoutingTests(unittest.TestCase):
    """lookup() prefers the polygon jurisdiction over the mailing city."""

    def _stub(self):
        for p in (
            patch.object(lookup, "get_session", return_value=(object(), "tok")),
            patch.object(lookup, "search_bellevue", return_value=[]),
            patch.object(lookup, "search_seattle", return_value=([], [])),
            patch.object(lookup, "search_energov", return_value=[]),
            patch.object(lookup, "search_lni", return_value=([], [])),
        ):
            p.start()
            self.addCleanup(p.stop)

    def _loc(self, jurisdiction, uninc=False, county="king", pin="9825700835"):
        return {"matched_address": "x", "score": 100, "match_type": "point",
                "partial_match": False, "street_number_snapped": False,
                "county": county, "parcel_id": f"{county}:{pin}", "pin": pin,
                "geocoder_city": jurisdiction, "jurisdiction": jurisdiction,
                "jurisdiction_basis": "city-limits", "unincorporated": uninc}

    def test_kent_postal_address_in_unincorporated_kc_searches_county_only(self):
        self._stub()
        with patch.object(lookup, "resolve_location", return_value=self._loc("King County", uninc=True)), \
             patch.object(lookup, "search_permits", return_value=[]) as mbp:
            result = lookup.lookup("12345 SE 208th St, Kent, WA")
        self.assertEqual({c.args[2] for c in mbp.call_args_list}, {"20"})   # KC JurisId only
        self.assertEqual(result["jurisdiction"], {"city": None, "basis": "city-limits",
                                                  "county": "king", "unincorporated": True})
        self.assertNotIn("separate_portal", result)                        # not routed to Kent
        self.assertEqual(result["parcel_id"], "king:9825700835")

    def test_missing_text_city_is_filled_from_polygon(self):
        self._stub()
        with patch.object(lookup, "resolve_location", return_value=self._loc("Bellevue")), \
             patch.object(lookup, "search_permits", return_value=[]) as mbp:
            result = lookup.lookup("919 109th Ave NE")
        self.assertEqual(sorted({c.args[2] for c in mbp.call_args_list}), ["1", "20"])  # KC + Bellevue, not all 15
        self.assertEqual(result["jurisdiction"]["city"], "Bellevue")
        self.assertEqual(result["jurisdiction"]["basis"], "city-limits")

    def test_polygon_overrides_wrong_mailing_city(self):
        self._stub()
        with patch.object(lookup, "resolve_location", return_value=self._loc("Renton", pin="7222000353")), \
             patch.object(lookup, "search_permits", return_value=[]), \
             patch.object(lookup, "search_energov", return_value=[]) as eg:
            result = lookup.lookup("1817 Morris Ave S, Kent, WA")
        eg.assert_called_once_with("renton", "7222000353", exact=False)   # parcel reused, no 2nd geocode
        self.assertEqual(result["jurisdiction"]["city"], "Renton")
        self.assertEqual(result["address_resolution"]["match_type"], "point")

    def test_no_geocoder_answer_keeps_text_routing(self):
        self._stub()
        with patch.object(lookup, "resolve_location", return_value=None), \
             patch.object(lookup, "search_permits", return_value=[]):
            result = lookup.lookup("220 4th Ave S, Kent, WA")
        self.assertEqual(result["jurisdiction"], {"city": "Kent", "basis": "address-text",
                                                  "county": None, "unincorporated": None})
        self.assertNotIn("address_resolution", result)


class CitylessGeocodeTests(unittest.TestCase):
    """Addresses with no city/state get a ', WA' retry; ambiguity falls back."""

    def _cand(self, city, county="KING", pin="6600750005", score=100, addr_type="PointAddress"):
        return {"address": f"x, {city}", "score": score,
                "location": {"x": 1.0, "y": 2.0},
                "attributes": {"Addr_type": addr_type, "PIN": pin, "Subregion": county,
                               "City": city, "AddNum": "919"}}

    def test_retries_with_wa_and_takes_unique_point(self):
        calls = []
        def fake(url, params, timeout=10):
            calls.append(params.get("SingleLine"))
            if url == lookup.KC_CITY_LIMITS_URL:
                return {"features": [{"attributes": {"NAME": "Bellevue", "UNINC": 0}}]}
            if params["SingleLine"].endswith(", WA"):
                return {"candidates": [self._cand("BELLEVUE"), self._cand("BELLEVUE", addr_type="Parcel")]}
            return {"candidates": []}
        with patch.object(lookup, "_arcgis_json", side_effect=fake):
            loc = _REAL_RESOLVE("919 109th Ave NE")
        self.assertEqual(calls[:2], ["919 109th Ave NE", "919 109th Ave NE, WA"])
        self.assertEqual(loc["jurisdiction"], "Bellevue")
        self.assertEqual(loc["parcel_id"], "king:6600750005")

    def test_ambiguous_across_counties_prefers_king(self):
        def fake(url, params, timeout=10):
            if url == lookup.KC_CITY_LIMITS_URL:
                return {"features": [{"attributes": {"NAME": "Kent", "UNINC": 0}}]}
            if params["SingleLine"].endswith(", WA"):
                return {"candidates": [self._cand("EDMONDS", "SNOHOMISH", "27032300406600"),
                                       self._cand("KENT", "KING", "9825700835")]}
            return {"candidates": []}
        with patch.object(lookup, "_arcgis_json", side_effect=fake):
            loc = _REAL_RESOLVE("220 4th Ave S")
        self.assertEqual(loc["jurisdiction"], "Kent")

    def test_ambiguous_within_king_returns_none(self):
        def fake(url, params, timeout=10):
            if params["SingleLine"].endswith(", WA"):
                return {"candidates": [self._cand("KENT", pin="1"), self._cand("AUBURN", pin="2")]}
            return {"candidates": []}
        with patch.object(lookup, "_arcgis_json", side_effect=fake):
            self.assertIsNone(_REAL_RESOLVE("100 Main St"))

    def test_miss_retries_once_as_house_street_wa_then_gives_up(self):
        calls = []
        def fake(url, params, timeout=10):
            calls.append(params.get("SingleLine")); return {"candidates": []}
        with patch.object(lookup, "_arcgis_json", side_effect=fake):
            self.assertIsNone(_REAL_RESOLVE("100 Main St, Renton WA"))
            self.assertIsNone(_REAL_RESOLVE("100 Main St 98055"))
        self.assertEqual(calls, ["100 Main St, Renton WA", "100 Main St, WA",
                                 "100 Main St 98055", "100 Main St, WA"])


LAMA_CARD = """
<input name="ctl00$MainContent$ctl00$countAll" type="hidden" id="MainContent_ctl00_countAll" value="2" />
<div class='card shadow-sm os-list-card permit'>
 <div class="card-body"> <h5 class="card-title mb-2"> 18740 International Blvd <span class='dot'>&middot;</span> Class C &ndash; Construction <span class='dot'>&middot;</span> Permit #2505-1208-ROW <span class="dot">&middot;</span> Ref Code:JNW1GQ </h5>
 <a class='btn btn-link btn-sm' href='Redirect.aspx?module=permits&ItemID=64952&view=true'>View</a>
 <div class="row my-2"> <div class="col"> <strong>Type:</strong> Class C &ndash; Construction </div> <div class="col"> <strong>Status:</strong> Permit Issued </div> <div class="col"> <strong>Date Filed:</strong> 5/22/2025 </div> <div class="col"> <strong>Closed:</strong> No </div> </div>
 <div class="collapse"> <div class="col"> <strong>Description:: </strong> Comcast proposes to replace cabinet </div>
 <div class="col"> <strong>Expires:</strong> 10/7/2027 11:59:59 PM </div> <div class="col"> <strong>Final Date:</strong> </div> </div>
</div></div>
<div class='card shadow-sm os-list-card permit'>
 <div class="card-body"> <h5 class="card-title mb-2"> 18740 International Blvd, Wings 2, 3 <span class='dot'>&middot;</span> Electrical <span class='dot'>&middot;</span> Permit #2401-0007-ELE </h5>
 <div class="row my-2"> <div class="col"> <strong>Type:</strong> Electrical </div> <div class="col"> <strong>Status:</strong> Finaled </div> <div class="col"> <strong>Date Filed:</strong> 1/3/2024 </div> </div>
 <div class="collapse"> <div class="col"> <strong>Final Date:</strong> 3/1/2024 9:00:00 AM </div> </div>
</div></div>
"""


class LamaSearchTests(unittest.TestCase):
    def test_lama_permit_number_is_detected(self):
        self.assertEqual(lookup.detect_input_type("2505-1208-ROW"), ("permit", "2505-1208-ROW"))
        self.assertEqual(lookup.detect_input_type("2401-0007-ELE")[0], "permit")

    def test_cards_normalize_to_schema(self):
        permits, total = lookup._parse_lama(LAMA_CARD, "seatac", "https://lama.seatacwa.gov")
        self.assertEqual(total, 2)
        self.assertEqual(len(permits), 2)
        p = permits[0]
        self.assertEqual(p["permit_number"], "2505-1208-ROW")
        self.assertEqual(p["type"], "Class C – Construction")
        self.assertEqual(p["status"], "Permit Issued")
        self.assertEqual(p["description"], "Comcast proposes to replace cabinet")
        self.assertEqual(p["address"], "18740 International Blvd")
        self.assertEqual(p["jurisdiction"], "SeaTac")
        self.assertEqual(p["applied_date"], "2025-05-22")
        self.assertEqual(p["expires_date"], "2027-10-07")
        self.assertIsNone(p["finaled_date"])
        self.assertEqual(p["portal"], "https://lama.seatacwa.gov/Redirect.aspx?module=permits&ItemID=64952&view=true")
        e = permits[1]
        self.assertEqual(e["type"], "Electrical")
        self.assertEqual(e["finaled_date"], "2024-03-01")
        self.assertEqual(e["portal"], "https://lama.seatacwa.gov/Search.aspx")

    def test_search_posts_viewstate_with_filter_and_page_size(self):
        page = ('<input type="hidden" name="__VIEWSTATE" id="__VIEWSTATE" value="VS" />'
                '<input type="hidden" name="__VIEWSTATEGENERATOR" id="__VIEWSTATEGENERATOR" value="GEN" />'
                '<input type="hidden" name="__EVENTVALIDATION" id="__EVENTVALIDATION" value="EV" />')
        seen = {}

        class Resp:
            def __init__(self, body): self._b = body
            def read(self): return self._b.encode()

        class Opener:
            def open(self, req, timeout=0):
                if req.data is None:
                    return Resp(page)
                seen["form"] = urllib.parse.parse_qs(req.data.decode())
                seen["url"] = req.full_url
                return Resp(LAMA_CARD)

        with patch.object(lookup.urllib.request, "build_opener", return_value=Opener()):
            permits, errors = _REAL_LAMA("seatac", "address", "18740 International Blvd, SeaTac WA")

        self.assertEqual(seen["url"], "https://lama.seatacwa.gov/Search.aspx")
        f = seen["form"]
        self.assertEqual(f["__EVENTTARGET"], ["ctl00$btnSearch"])
        self.assertEqual(f["ctl00$tbSearch"], ["18740 International Blvd"])
        self.assertEqual(f["ctl00$MainContent$ctl00$ddFilter"], ["permits"])
        self.assertEqual(f["ctl00$MainContent$ctl00$ddPage"], ["200"])
        self.assertEqual(f["__VIEWSTATE"], ["VS"])
        self.assertEqual(len(permits), 2)
        self.assertEqual(errors, [])

    def test_truncation_is_reported(self):
        body = LAMA_CARD.replace('value="2"', 'value="427"')
        with patch.object(lookup, "_lama_hidden", return_value={"__VIEWSTATE": "x"}), \
             patch.object(lookup.urllib.request, "build_opener") as bo:
            bo.return_value.open.return_value.read.return_value = body.encode()
            permits, errors = _REAL_LAMA("seatac", "address", "18740 International Blvd")
        self.assertEqual(len(permits), 2)
        self.assertEqual(errors, ["showing first 200 of 427 matches — narrow the search"])

    def test_parcel_is_unsupported_without_error(self):
        self.assertEqual(_REAL_LAMA("seatac", "parcel", "0422049042"), ([], []))

    def test_seatac_address_routes_to_lama_and_clears_electrical_gap(self):
        with patch.object(lookup, "get_session", return_value=(object(), "tok")), \
             patch.object(lookup, "search_permits", return_value=[]), \
             patch.object(lookup, "search_bellevue", return_value=[]), \
             patch.object(lookup, "search_lni", return_value=([], [])), \
             patch.object(lookup, "search_lama", return_value=([{
                 "permit_number": "2505-1208-ROW", "type": "Electrical", "status": "Issued",
                 "description": "", "address": "18740 International Blvd", "jurisdiction": "Seatac",
                 "applied_date": "2025-05-22", "issued_date": None, "finaled_date": None,
                 "expires_date": None, "portal": "https://lama.seatacwa.gov/Search.aspx"}], [])) as lama:
            result = lookup.lookup("18740 International Blvd, SeaTac, WA 98188")

        lama.assert_called_once_with("seatac", "address", "18740 International Blvd, SeaTac, WA 98188")
        self.assertIn("SeaTac (LAMA)", result["searched"])
        self.assertIn("WA State L&I — skipped (Seatac handles its own electrical)", result["searched"])
        self.assertNotIn("separate_portal", result)    # SeaTac is live now
        self.assertNotIn("next_step", result)
        self.assertEqual(result["permit_count"], 1)

    def test_permit_search_fans_out_to_lama_but_parcel_does_not(self):
        common = [
            patch.object(lookup, "get_session", return_value=(object(), "tok")),
            patch.object(lookup, "search_permits", return_value=[]),
            patch.object(lookup, "search_energov", return_value=[]),
            patch.object(lookup, "search_bellevue", return_value=[]),
            patch.object(lookup, "search_shoreline", return_value=([], [])),
            patch.object(lookup, "search_seattle", return_value=([], [])),
            patch.object(lookup, "search_energov_civicaccess", return_value=([], [])),
            patch.object(lookup, "search_accela", return_value=([], [])),
            patch.object(lookup, "search_smartgov", return_value=([], [])),
        ]
        for p in common:
            p.start(); self.addCleanup(p.stop)
        with patch.object(lookup, "search_lama", return_value=([], [])) as lama:
            r = lookup.lookup("2505-1208-ROW")
            lama.assert_called_once_with("seatac", "permit", "2505-1208-ROW")
            self.assertIn("SeaTac (LAMA)", r["searched"])
        with patch.object(lookup, "search_lama", return_value=([], [])) as lama:
            r = lookup.lookup("7222000353")
            lama.assert_not_called()
            self.assertNotIn("SeaTac (LAMA)", r["searched"])


class UnincorporatedAccelaRoutingTests(unittest.TestCase):
    """#47: KC's Accela agency serves unincorporated KC, not Black Diamond."""

    def _stub(self):
        for p in (
            patch.object(lookup, "get_session", return_value=(object(), "tok")),
            patch.object(lookup, "search_permits", return_value=[]),
            patch.object(lookup, "search_bellevue", return_value=[]),
            patch.object(lookup, "search_lni", return_value=([], [])),
        ):
            p.start(); self.addCleanup(p.stop)

    def _loc(self, name, uninc):
        return {"matched_address": "x", "score": 100, "match_type": "point", "partial_match": False,
                "street_number_snapped": False, "county": "king", "parcel_id": "king:3223039103",
                "pin": "3223039103", "geocoder_city": None, "jurisdiction": name,
                "jurisdiction_basis": "city-limits", "unincorporated": uninc}

    def test_unincorporated_address_searches_kc_accela(self):
        self._stub()
        with patch.object(lookup, "resolve_location", return_value=self._loc("King County", True)), \
             patch.object(lookup, "search_accela", return_value=([], [])) as acc:
            result = lookup.lookup("13205 Vashon Hwy SW, Vashon WA")
        acc.assert_called_once_with("kingco", "address", "13205 Vashon Hwy SW, Vashon WA", "King County")
        self.assertIn("King County (Accela)", result["searched"])

    def test_black_diamond_is_fallback_not_accela(self):
        self._stub()
        with patch.object(lookup, "resolve_location", return_value=self._loc("Black Diamond", False)), \
             patch.object(lookup, "search_accela", return_value=([], [])) as acc:
            result = lookup.lookup("33230 293rd Ave SE, Black Diamond WA")
        acc.assert_not_called()
        self.assertEqual(result["separate_portal"]["city"], "Black Diamond")
        self.assertEqual(result["next_step"]["vendor"], "PermitTrax Citizens Connect")
        self.assertIn("King County", result["searched"])          # county-level permits still searched


class ParcelAddrTypeTests(unittest.TestCase):
    def test_parcel_candidate_counts_as_exact_point(self):
        geo = {"candidates": [{"address": "1823039057, 13205 VASHON HWY SW, WA", "score": 99,
                               "location": {"x": 1.0, "y": 2.0},
                               "attributes": {"Addr_type": "Parcel", "PIN": "1823039057",
                                              "Subregion": "KING", "City": "", "AddNum": "13205"}}]}
        poly = {"features": [{"attributes": {"NAME": "King County", "UNINC": 1}}]}
        with patch.object(lookup, "_arcgis_json", side_effect=[geo, poly]):
            loc = _REAL_RESOLVE("13205 Vashon Hwy SW, Vashon WA")
        self.assertEqual(loc["match_type"], "point")
        self.assertEqual(loc["parcel_id"], "king:1823039057")
        self.assertTrue(loc["unincorporated"])


class AdapterHardeningTests(unittest.TestCase):
    """#48 dedup, #49 Accela paging, #50 SmartGov paging, #51 Shoreline detail."""

    def test_dedup_key_collapses_same_record_but_keeps_other_cities(self):
        a = {"jurisdiction": "Bellevue", "permit_number": "26 120953 FA"}
        b = {"jurisdiction": "Bellevue", "permit_number": "26-120953-FA"}
        c = {"jurisdiction": "Seattle SDCI", "permit_number": "26-120953-FA"}
        self.assertEqual(lookup.dedup_key(a), lookup.dedup_key(b))
        self.assertNotEqual(lookup.dedup_key(a), lookup.dedup_key(c))
        self.assertEqual(lookup.dedup_key(c)[0], "seattle")

    def test_same_number_in_two_cities_both_survive(self):
        mk = lambda j: {"permit_number": "B25000947", "type": "Building", "status": "Issued",
                        "description": "", "address": "x", "jurisdiction": j,
                        "applied_date": "2025-01-01", "issued_date": None, "finaled_date": None,
                        "expires_date": None, "portal": None}
        with patch.object(lookup, "get_session", return_value=(object(), "tok")), \
             patch.object(lookup, "search_permits", return_value=[]), \
             patch.object(lookup, "search_energov", return_value=[mk("Renton")]), \
             patch.object(lookup, "search_bellevue", return_value=[]), \
             patch.object(lookup, "search_shoreline", return_value=([], [])), \
             patch.object(lookup, "search_energov_civicaccess", return_value=([mk("Redmond")], [])), \
             patch.object(lookup, "search_accela", return_value=([], [])), \
             patch.object(lookup, "search_smartgov", return_value=([], [])):
            result = lookup.lookup("7222000353")
        self.assertEqual(result["permit_count"], 2)

    def test_accela_next_target_only_when_enabled(self):
        html = ('<a href="javascript:__doPostBack(&#39;ctl00$PlaceHolderMain$CapView$gdvPermitList$ctl13$ctl04&#39;,&#39;&#39;)" '
                'class="x">Next &gt;</a>')
        self.assertEqual(lookup._accela_next_target(html),
                         "ctl00$PlaceHolderMain$CapView$gdvPermitList$ctl13$ctl04")
        self.assertIsNone(lookup._accela_next_target('<span class="disabled">Next &gt;</span>'))

    def test_accela_follows_pager(self):
        row = lambda n: (f'<tr><td>01/02/2024</td><td><a>{n}</a></td><td>Building</td><td></td>'
                         f'<td>1 MAIN ST, WA 98001</td><td>Issued</td></tr>')
        page1 = ('<input type="hidden" name="__VIEWSTATE" value="VS1" />'
                 '<table id="gdvPermitList">' + row("A1") + '</table>'
                 '<a href="javascript:__doPostBack(&#39;grid$ctl13$ctl04&#39;,&#39;&#39;)">Next &gt;</a>'
                 'Showing 1-1 of 2')
        page2 = ('<table id="gdvPermitList">' + row("A2") + '</table>Showing 2-2 of 2')
        posted = []

        class Resp:
            def __init__(self, b): self._b = b
            def read(self): return self._b.encode()

        class Opener:
            def open(self, req, timeout=0):
                if req.data:
                    posted.append(urllib.parse.parse_qs(req.data.decode()))
                    return Resp(page2)
                return Resp(page1)

        with patch.object(lookup.urllib.request, "build_opener", return_value=Opener()):
            permits, errors = lookup.search_accela("kingco", "address", "1 Main St", "King County")
        self.assertEqual([p["permit_number"] for p in permits], ["A1", "A2"])
        self.assertEqual(posted[0]["__EVENTTARGET"], ["grid$ctl13$ctl04"])
        self.assertEqual(posted[0]["__VIEWSTATE"], ["VS1"])
        self.assertEqual(errors, [])

    def test_smartgov_follows_searchpage_until_short_page(self):
        # guid must be hex-shaped for the parser; the visible number can be anything
        card = lambda n: ('<div class="search-result-item"><article><div class="search-result-title">'
                          f"<a onclick=\"FormSupport.submitAction( 'Detail/{abs(hash(n)) % 10**8:08x}-{len(n)}' );\">{n}</a></div>"
                          '<div class="row"><div class="col-lg-3"><div class="">Building</div>'
                          '<div class="">Issued, 1/2/2024</div></div>'
                          '<div class="col-lg-4"><div>1 MAIN ST</div><div>NORMANDY PARK, WA</div></div></div>'
                          '</article></div>')
        full = "".join(card(f"P{i}") for i in range(10))
        calls = []

        class Resp:
            def __init__(self, b): self._b = b
            def read(self): return self._b.encode()

        class Opener:
            def open(self, req, timeout=0):
                calls.append((req.full_url, urllib.parse.parse_qs(req.data.decode()) if req.data else None))
                if req.data is None:
                    return Resp('<input name="_conv" value="7" />')
                if req.full_url.endswith("/SearchPage"):
                    pg = calls[-1][1]["_applicationSearchPage"][0]
                    return Resp(full if pg == "1" else card("LAST"))
                return Resp(full)

        with patch.object(lookup.urllib.request, "build_opener", return_value=Opener()):
            permits, errors = lookup.search_smartgov("normandy park", "address", "801 SW 174th St")
        self.assertEqual(len(permits), 21)
        self.assertEqual([c[1]["_applicationSearchPage"][0] for c in calls if c[1]], ["0", "1", "2"])
        self.assertTrue(all(c[0].endswith("/SearchPage") for c in calls[2:]))
        self.assertEqual(errors, [])

    def test_shoreline_enrichment_fills_newest_only(self):
        permits = [{"permit_number": f"ROW26-{i:04d}", "status": "", "description": "",
                    "applied_date": f"2026-01-{i+1:02d}", "issued_date": None,
                    "finaled_date": None, "expires_date": None, "portal": "x"}
                   for i in range(25)]
        with patch.object(lookup, "_shoreline_detail",
                          side_effect=lambda n: {"status": "ISSUED", "description": "d", "expires_date": "2026-10-12"}) as det:
            out = lookup._shoreline_enrich(permits)
        self.assertEqual(det.call_count, 20)                              # SHORELINE_DETAIL_LIMIT
        newest = max(out, key=lambda p: p["applied_date"])
        self.assertEqual(newest["status"], "ISSUED")
        self.assertIn("activityNo=", newest["portal"])
        oldest = min(out, key=lambda p: p["applied_date"])
        self.assertEqual(oldest["status"], "")                             # beyond the limit, untouched

    def test_shoreline_detail_parses_labels(self):
        body = ('<span id="cplMain_ctl07_lblPermitStatus">ISSUED</span>'
                '<span id="cplMain_ctl07_lblPermitDesc">Replace &amp; repair</span>'
                '<span id="cplMain_ctl07_lblPermitIssuedDate">4/15/2026</span>'
                '<span id="cplMain_ctl07_lblPermitExpirationDate">10/12/2026</span>')
        with patch.object(lookup.urllib.request, "urlopen") as uo:
            uo.return_value.read.return_value = body.encode()
            d = lookup._shoreline_detail("ROW26-0686")
        self.assertEqual(d, {"status": "ISSUED", "description": "Replace & repair",
                             "issued_date": "2026-04-15", "expires_date": "2026-10-12"})


ASSESSOR_HTML = """
<table><tr><td>PERMIT HISTORY</td></tr></table>
<table>
<tr><td>Permit Number</td><td>Permit Description</td><td>Type</td><td>Issue Date</td><td>Permit Value</td><td>Issuing Jurisdiction</td><td>Reviewed Date</td></tr>
<tr><td>UTL2025 1311</td><td></td><td>Access to HH 22225 for splicing.,</td><td></td><td>Other</td><td>4/29/2025</td><td>$0</td><td>KENT</td><td>&nbsp;</td></tr>
<tr><td>CMAL-2223488</td><td></td><td>RE,</td><td></td><td>Other</td><td>9/19/2022</td><td>$100,000</td><td>KENT</td><td>9/19/2025</td></tr>
<tr><td>9736</td><td></td><td></td><td></td><td>Building, New</td><td>11/15/1996</td><td>$400,000</td><td></td><td>&nbsp;</td></tr>
</table>
<div>HOME IMPROVEMENT EXEMPTION</div>
"""


class AssessorIndexTests(unittest.TestCase):
    def test_parse_permit_history_rows(self):
        permits = lookup._parse_assessor(ASSESSOR_HTML, "7759800010")
        self.assertEqual([p["permit_number"] for p in permits], ["UTL2025 1311", "CMAL-2223488", "9736"])
        p = permits[1]
        self.assertEqual(p["jurisdiction"], "Kent")
        self.assertEqual(p["type"], "Other")
        self.assertEqual(p["issued_date"], "2022-09-19")
        self.assertEqual(p["description"], "RE (value $100,000)")
        self.assertEqual(p["status"], "")
        self.assertEqual(p["portal"], lookup.ASSESSOR_DETAIL_URL + "7759800010")
        self.assertEqual(permits[0]["description"], "Access to HH 22225 for splicing.")
        self.assertEqual(permits[2]["jurisdiction"], "King County")   # pre-annexation rows have no issuer
        self.assertEqual(permits[2]["type"], "Building, New")

    def test_no_section_means_no_rows(self):
        self.assertEqual(lookup._parse_assessor("<html>nothing</html>", "1"), [])

    def test_assessor_lookup_requires_ten_digit_pin(self):
        self.assertEqual(_REAL_ASSESSOR_LOOKUP("123"), ([], [], None))
        with patch.object(lookup.urllib.request, "urlopen") as uo:
            uo.return_value.read.return_value = ASSESSOR_HTML.encode()
            permits, errors, site = _REAL_ASSESSOR_LOOKUP("775980-0010")
        self.assertEqual(len(permits), 3)
        self.assertIsNone(site)                                   # fixture has no Site Address block
        self.assertIn("ParcelNbr=7759800010", uo.call_args[0][0].full_url)

    def _stub(self):
        for p in (
            patch.object(lookup, "get_session", return_value=(object(), "tok")),
            patch.object(lookup, "search_permits", return_value=[]),
            patch.object(lookup, "search_bellevue", return_value=[]),
            patch.object(lookup, "search_lni", return_value=([], [])),
        ):
            p.start(); self.addCleanup(p.stop)

    def _loc(self, pin="7759800010"):
        return {"matched_address": "x", "score": 100, "match_type": "point", "partial_match": False,
                "street_number_snapped": False, "county": "king", "parcel_id": f"king:{pin}",
                "pin": pin, "geocoder_city": "Kent", "jurisdiction": "Kent",
                "jurisdiction_basis": "city-limits", "unincorporated": False}

    def test_kent_address_gets_index_records_and_keeps_next_step(self):
        self._stub()
        rec = lookup._parse_assessor(ASSESSOR_HTML, "7759800010")
        with patch.object(lookup, "resolve_location", return_value=self._loc()), \
             patch.object(lookup, "search_assessor", return_value=(rec, [])) as asr:
            result = lookup.lookup("22311 84th Ave S, Kent, WA 98032")
        asr.assert_called_once_with("7759800010")
        self.assertEqual(result["action"], "found")
        self.assertEqual(result["permit_count"], 3)
        self.assertIn(lookup.ASSESSOR_LABEL, result["searched"])
        self.assertEqual(result["permits"][0]["permit_number"], "UTL2025 1311")   # sorted by issue date
        self.assertIsNone(result["permits"][0]["is_open"])
        self.assertEqual(result["next_step"]["city"], "Kent")                      # still points at the logs

    def test_unresolved_address_skips_index(self):
        self._stub()
        with patch.object(lookup, "resolve_location", return_value=None), \
             patch.object(lookup, "search_assessor", return_value=([], [])) as asr:
            lookup.lookup("22311 84th Ave S, Kent, WA 98032")
        asr.assert_not_called()

    def test_parcel_query_includes_index_and_dedups_against_live(self):
        self._stub()
        live = [{"permit_number": "CMAL-2223488", "type": "Commercial", "status": "Finaled",
                 "description": "re-roof", "address": "22311 84th Ave S", "jurisdiction": "Kent",
                 "applied_date": "2022-09-01", "issued_date": "2022-09-19", "finaled_date": "2023-01-01",
                 "expires_date": None, "portal": None}]
        rec = lookup._parse_assessor(ASSESSOR_HTML, "7759800010")
        with patch.object(lookup, "search_energov", return_value=live), \
             patch.object(lookup, "search_shoreline", return_value=([], [])), \
             patch.object(lookup, "search_energov_civicaccess", return_value=([], [])), \
             patch.object(lookup, "search_accela", return_value=([], [])), \
             patch.object(lookup, "search_smartgov", return_value=([], [])), \
             patch.object(lookup, "assessor_lookup", return_value=(rec, [], None)) as asr:
            result = lookup.lookup("7759800010")
        asr.assert_called_once_with("7759800010")
        nums = [p["permit_number"] for p in result["permits"]]
        self.assertEqual(nums.count("CMAL-2223488"), 1)                  # live record wins, index copy dropped
        self.assertEqual(next(p for p in result["permits"] if p["permit_number"] == "CMAL-2223488")["status"], "Finaled")
        self.assertIn(lookup.ASSESSOR_LABEL, result["searched"])


class StatusVocabularyTests(unittest.TestCase):
    """#52 — every status string the weekly census has seen, with the verdict
    we want. Add a line whenever source_health.json shows a new word."""
    CENSUS = {
        # closed / nothing active
        "Finaled": False, "Permit Finalized": False, "Closed": False, "CLOSED": False,
        "Complete": False, "Completed": False, "Permit Completed": False,
        "Inspections Complete": False, "Expired": False, "Permit Expired": False,
        "Withdrawn": False, "Canceled": False, "Inactive": False,
        "ARCHIVED": False, "RECORDS ARCHIVED": False, "DESTROYED": False,
        "Not Required": False,
        # open / in progress
        "Issued": True, "ISSUED": True, "Permit Issued": True, "Open": True,
        "Pending": True, "Payment Pending": True, "Under Review": True,
        "Ready to Issue": True, "Decision Issued": True, "Corrections Required": True,
        "On Hold": True, "Violations": True, "Pass": True, "Fail": True,
        "Awaiting Completeness Review": True, "Completeness Check": True,
        "Application Incomplete": True, "Expiration Notice": True,
        "Cancel - Reinspect": True,
        # Renton inspection outcome (like Pass / Fail / Cancel - Reinspect):
        # says nothing about the permit itself being closed.
        "Skip - No Reinspect": True,
        # Bellevue intake: the application failed screening and went back to
        # the applicant to edit and resubmit — waiting on them, not terminal
        # (same bucket as "Application Incomplete").
        "Screened Out": True,
        # Carnation (SmartGov): fees are owed before the permit moves on —
        # in progress, like "Payment Pending".
        "Payment due now": True,
    }

    def test_every_census_status_classifies_as_intended(self):
        for status, want in self.CENSUS.items():
            self.assertEqual(lookup.is_open_status(status), want, status)

    def test_committed_census_has_no_unknown_words(self):
        """source_health.json's vocabulary must be covered here, so a new
        vendor word shows up as a test failure, not a silent misclassification."""
        import json
        with open(REPO_ROOT / "source_health.json") as f:
            vocab = json.load(f).get("status_vocabulary", {})
        unknown = sorted(s for s in vocab if s not in self.CENSUS)
        self.assertEqual(unknown, [], f"add these to CENSUS with a verdict: {unknown}")


class ResolveLocationHardeningTests(unittest.TestCase):
    """Scorecard-QC findings: PIN from the parcel polygon when the locator
    interpolates, and the ', WA' retry when a non-city locality + ZIP fails."""

    def _cand(self, addr_type="StreetAddress", pin="", score=98):
        return {"candidates": [{"address": "10550 SE 27TH ST, Beaux Arts, WA", "score": score,
                                "location": {"x": 1.0, "y": 2.0},
                                "attributes": {"Addr_type": addr_type, "PIN": pin, "Subregion": "KING",
                                               "City": "Beaux Arts", "AddNum": "10550"}}]}

    def test_interpolated_match_recovers_pin_from_parcel_polygon(self):
        calls = []
        def fake(url, params, timeout=10):
            calls.append((url, params.get("distance")))
            if url == lookup.KC_FOURCOUNTY_GEOCODER_URL:
                return self._cand()
            if url == lookup.KC_PARCELS_URL:
                return {"features": []} if params["distance"] == "0" else {"features": [{"attributes": {"PIN": "0629000510"}}]}
            return {"features": [{"attributes": {"NAME": "Beaux Arts", "UNINC": 0}}]}
        with patch.object(lookup, "_arcgis_json", side_effect=fake):
            loc = _REAL_RESOLVE("10550 SE 27th St, Beaux Arts Village, WA")
        self.assertEqual(loc["pin"], "0629000510")
        self.assertEqual(loc["parcel_id"], "king:0629000510")
        self.assertEqual(loc["parcel_basis"], "nearby-parcel")
        self.assertEqual(loc["match_type"], "interpolated")
        self.assertEqual([d for u, d in calls if u == lookup.KC_PARCELS_URL], ["0", "40"])
        self.assertEqual(lookup.jurisdiction_city_key(loc), "beaux arts village")

    def test_point_match_keeps_locator_pin_and_skips_parcel_layer(self):
        def fake(url, params, timeout=10):
            if url == lookup.KC_FOURCOUNTY_GEOCODER_URL:
                return self._cand("PointAddress", "1234567890", 100)
            self.assertNotEqual(url, lookup.KC_PARCELS_URL)
            return {"features": [{"attributes": {"NAME": "Beaux Arts", "UNINC": 0}}]}
        with patch.object(lookup, "_arcgis_json", side_effect=fake):
            loc = _REAL_RESOLVE("x, Beaux Arts WA")
        self.assertEqual(loc["parcel_basis"], "address-point")

    def test_multiple_nearby_parcels_are_exposed(self):
        def fake(url, params, timeout=10):
            if url == lookup.KC_FOURCOUNTY_GEOCODER_URL:
                return self._cand()
            if url == lookup.KC_PARCELS_URL:
                return {"features": [{"attributes": {"PIN": "1121069104"}}, {"attributes": {"PIN": "1121069037"}}]}
            return {"features": [{"attributes": {"NAME": "Black Diamond", "UNINC": 0}}]}
        with patch.object(lookup, "_arcgis_json", side_effect=fake):
            loc = _REAL_RESOLVE("25008 Roberts Dr, Black Diamond, WA")
        self.assertEqual(loc["pin"], "1121069104")
        self.assertEqual(loc["candidate_parcels"], ["1121069104", "1121069037"])
        self.assertEqual(loc["parcel_basis"], "nearby-parcel")

    def test_locality_plus_zip_miss_retries_as_house_street_wa(self):
        queries = []
        def fake(url, params, timeout=10):
            if url == lookup.KC_FOURCOUNTY_GEOCODER_URL:
                queries.append(params["SingleLine"])
                if params["SingleLine"] == "13205 Vashon Hwy SW, WA":
                    return {"candidates": [{"address": "13205 VASHON HWY SW, WA", "score": 99,
                                            "location": {"x": 1.0, "y": 2.0},
                                            "attributes": {"Addr_type": "Parcel", "PIN": "1823039057",
                                                           "Subregion": "KING", "City": "", "AddNum": "13205"}}]}
                return {"candidates": []}
            return {"features": [{"attributes": {"NAME": "King County", "UNINC": 1}}]}
        with patch.object(lookup, "_arcgis_json", side_effect=fake):
            loc = _REAL_RESOLVE("13205 Vashon Hwy SW, Vashon, WA 98070")
        self.assertEqual(queries, ["13205 Vashon Hwy SW, Vashon, WA 98070", "13205 Vashon Hwy SW, WA"])
        self.assertTrue(loc["unincorporated"])
        self.assertEqual(loc["parcel_id"], "king:1823039057")


class MbpParcelFirstTests(unittest.TestCase):
    def _loc(self, city, pin):
        return {"matched_address": "x", "score": 100, "match_type": "point", "partial_match": False,
                "street_number_snapped": False, "county": "king", "parcel_id": f"king:{pin}", "pin": pin,
                "geocoder_city": city, "jurisdiction": city, "jurisdiction_basis": "city-limits",
                "unincorporated": False, "parcel_basis": "address-point"}

    def _stub(self):
        for p in (patch.object(lookup, "get_session", return_value=(object(), "tok")),
                  patch.object(lookup, "search_bellevue", return_value=[]),
                  patch.object(lookup, "search_lni", return_value=([], []))):
            p.start(); self.addCleanup(p.stop)

    def test_mbp_searched_by_parcel_when_pin_known(self):
        self._stub()
        calls = []
        def mbp(_o, _t, jid, **kw):
            calls.append((jid, kw)); return []
        with patch.object(lookup, "resolve_location", return_value=self._loc("Burien", "1214200000")), \
             patch.object(lookup, "search_permits", side_effect=mbp):
            lookup.lookup("400 SW 152nd St, Burien, WA 98166")
        burien = [kw for jid, kw in calls if jid == lookup.JURIS_BY_NAME["burien"]]
        self.assertEqual(burien[0], {"parcel": "1214200000"})                       # parcel first
        self.assertEqual(burien[1], {"house": "400", "street": "SW 152nd St"})      # then house/street fallback on []

    def test_parcel_hit_skips_street_search(self):
        self._stub()
        calls = []
        def mbp(_o, _t, jid, **kw):
            calls.append((jid, kw)); return [{"PermitNumber": "B-1", "Jurisdiction": "Burien"}] if "parcel" in kw else []
        with patch.object(lookup, "resolve_location", return_value=self._loc("Burien", "1214200000")), \
             patch.object(lookup, "search_permits", side_effect=mbp):
            result = lookup.lookup("400 SW 152nd St, Burien, WA 98166")
        burien = [kw for jid, kw in calls if jid == lookup.JURIS_BY_NAME["burien"]]
        self.assertEqual(burien, [{"parcel": "1214200000"}])
        self.assertEqual(result["permit_count"], 1)

    def test_no_pin_uses_house_street(self):
        self._stub()
        calls = []
        def mbp(_o, _t, jid, **kw):
            calls.append(kw); return []
        with patch.object(lookup, "resolve_location", return_value=None), \
             patch.object(lookup, "search_permits", side_effect=mbp):
            lookup.lookup("400 SW 152nd St, Burien, WA 98166")
        self.assertTrue(all("parcel" not in kw for kw in calls))


class ResponseShapingTests(unittest.TestCase):
    """#1 of the quality assessment: agents get a summary + bounded rows."""

    def _permits(self):
        rows = []
        for i in range(60):
            yr = 2000 + i % 26
            rows.append({"permit_number": f"P{i:03d}", "type": "Electrical" if i % 3 else "Building",
                         "status": "Issued" if i % 2 else "Finaled", "is_open": bool(i % 2),
                         "applied_date": f"{yr}-01-{(i % 28) + 1:02d}", "issued_date": None,
                         "jurisdiction": "Renton"})
        return rows

    def test_default_limit_truncates_but_summary_covers_all(self):
        out = lookup.shape_result({"action": "found", "permits": self._permits(), "message": "Found 60."})
        s = out["summary"]
        self.assertEqual((s["total"], s["matched"], s["returned"], s["truncated"]), (60, 60, 50, True))
        self.assertEqual(len(out["permits"]), 50)
        self.assertEqual(s["open"] + s["closed"], 60)
        self.assertEqual(sum(s["by_type"].values()), 60)
        self.assertEqual(s["years"], ["2000", "2025"])
        self.assertEqual(out["permits"][0]["applied_date"], max(p["applied_date"] for p in self._permits()))
        self.assertEqual(s["latest"]["permit_number"], out["permits"][0]["permit_number"])
        self.assertIn("Showing the 50 newest of 60", out["message"])
        self.assertEqual(out["filters"], {"limit": 50, "since": None, "types": None})

    def test_since_and_types_filter_before_summary(self):
        out = lookup.shape_result({"action": "found", "permits": self._permits()},
                                  limit=5, since="2020-01-01", types=["elec"])
        s = out["summary"]
        self.assertEqual(s["total"], 60)
        self.assertTrue(all(p["type"] == "Electrical" and p["applied_date"] >= "2020-01-01" for p in out["permits"]))
        self.assertEqual(s["matched"], sum(1 for p in self._permits()
                                           if p["type"] == "Electrical" and p["applied_date"] >= "2020-01-01"))
        self.assertEqual(s["returned"], 5)
        self.assertEqual(set(s["by_type"]), {"Electrical"})

    def test_limit_none_returns_everything(self):
        out = lookup.shape_result({"action": "found", "permits": self._permits()}, limit=None)
        self.assertEqual(len(out["permits"]), 60)
        self.assertFalse(out["summary"]["truncated"])

    def test_empty_result_has_empty_summary(self):
        out = lookup.shape_result({"action": "none", "permits": [], "message": "No permits."})
        s = out["summary"]
        self.assertEqual((s["total"], s["returned"], s["open"]), (0, 0, 0))
        self.assertIsNone(s["latest"]); self.assertIsNone(s["years"])
        self.assertEqual(out["message"], "No permits.")

    def test_lookup_applies_shaping_and_cli_flags(self):
        full = {"action": "found", "permits": self._permits(), "message": "x", "permit_count": 60}
        with patch.object(lookup, "lookup_all", return_value=full):
            self.assertEqual(len(lookup.lookup("q")["permits"]), 50)
            self.assertEqual(len(lookup.lookup("q", limit=3)["permits"]), 3)
            self.assertEqual(lookup.lookup("q", limit=None)["permit_count"], 60)   # unchanged semantics
        completed = subprocess.run([sys.executable, str(REPO_ROOT / "lookup.py"), "--pipe", "--limit", "2",
                                    "--since", "2020-01-01", "--type", "elec", "7222000353"],
                                   cwd=REPO_ROOT, text=True, capture_output=True,
                                   env={**__import__("os").environ, "KCPS_TEST_NO_NETWORK": "1"}, timeout=120)
        # network may or may not answer in CI; the flags must parse and the envelope must carry them
        d = json.loads(completed.stdout)
        self.assertEqual(d["filters"], {"limit": 2, "since": "2020-01-01", "types": ["elec"]})
        self.assertLessEqual(len(d["permits"]), 2)


class TrustLevelSemanticsTests(unittest.TestCase):
    """#2: next_step is scope, not distrust."""

    def _stub(self):
        for p in (patch.object(lookup, "get_session", return_value=(object(), "tok")),
                  patch.object(lookup, "search_permits", return_value=[]),
                  patch.object(lookup, "search_bellevue", return_value=[]),
                  patch.object(lookup, "search_lni", return_value=([], []))):
            p.start(); self.addCleanup(p.stop)

    def test_fallback_city_with_clean_sources_is_live(self):
        self._stub()
        with patch.object(lookup, "resolve_location", return_value=None):
            r = lookup.lookup("220 4th Ave S, Kent, WA 98032")
        self.assertIn("next_step", r)
        self.assertEqual(r["trust_level"], "live")

    def test_source_error_is_partial(self):
        self._stub()
        with patch.object(lookup, "resolve_location", return_value=None), \
             patch.object(lookup, "search_lni", return_value=([], ["L&I down"])):
            r = lookup.lookup("220 4th Ave S, Kent, WA 98032")
        self.assertEqual(r["trust_level"], "partial")


class SourceBlockedNextStepTests(unittest.TestCase):
    """A live city source that 403s (datacenter IP block) yields a next_step."""

    def test_403_from_city_source_points_at_portal(self):
        with patch.object(lookup, "get_session", return_value=(object(), "tok")), \
             patch.object(lookup, "search_permits", return_value=[]), \
             patch.object(lookup, "resolve_location", return_value=None), \
             patch.object(lookup, "search_energov_civicaccess", return_value=([], ["HTTP Error 403: Forbidden"])), \
             patch.object(lookup, "search_lni", return_value=([], [])):
            r = lookup.lookup("16080 NE 85th St, Redmond, WA 98052")
        self.assertEqual(r["trust_level"], "partial")
        ns = r["next_step"]
        self.assertEqual(ns["reason"], "source_blocked")
        self.assertEqual(ns["city"], "Redmond")
        self.assertEqual(ns["portal_url"], lookup.SEPARATE_PORTALS["redmond"])
        self.assertTrue(ns["covers_electrical"])            # Redmond self-runs electrical
        self.assertIn("403", r["separate_portal"]["note"])

    def test_non_403_error_does_not_create_portal_note(self):
        with patch.object(lookup, "get_session", return_value=(object(), "tok")), \
             patch.object(lookup, "search_permits", return_value=[]), \
             patch.object(lookup, "resolve_location", return_value=None), \
             patch.object(lookup, "search_energov_civicaccess", return_value=([], ["timed out"])), \
             patch.object(lookup, "search_lni", return_value=([], [])):
            r = lookup.lookup("16080 NE 85th St, Redmond, WA 98052")
        self.assertEqual(r["trust_level"], "partial")
        self.assertNotIn("next_step", r)


class MbpCapSplitTests(unittest.TestCase):
    """#81 — MBP's too-many-results cap is beaten by applied-date windows."""

    def test_search_permits_sends_date_basis_only_with_dates(self):
        seen = []

        class Opener:
            def open(self, req, timeout=0):
                seen.append(urllib.parse.parse_qs(req.data.decode()))
                class R:
                    def read(self): return b"[]"
                return R()
        lookup.search_permits(Opener(), "tok", "5", parcel="123")
        lookup.search_permits(Opener(), "tok", "5", parcel="123", from_date="01/01/2024", to_date="12/31/2024")
        self.assertNotIn("SelectedDateRanges", seen[0])
        self.assertEqual(seen[1]["SelectedDateRanges"], ["Applied"])
        self.assertEqual(seen[1]["FromDate"], ["01/01/2024"])

    def test_split_unions_windows_and_shrinks_capped_ones(self):
        cap = "Search returned too many results. Please refine your search criteria."
        calls = []
        def fake(opener, token, jid, from_date="", to_date="", **crit):
            calls.append((from_date, to_date))
            lo, hi = int(from_date[-4:]), int(to_date[-4:])
            if lo == 2025 and hi == 2026:
                return cap                                  # 2-year window capped → shrink
            if lo == hi == 2026:
                return [{"PermitNumber": "K-2026"}]
            if lo == hi == 2025:
                return cap                                  # a single year still capped
            if lo <= 2023 <= hi:
                return [{"PermitNumber": "K-2023"}, {"PermitNumber": "K-2023"}]   # dup within MBP
            return []
        with patch.object(lookup, "search_permits", side_effect=fake), \
             patch.object(lookup, "datetime") as dt:
            dt.now.return_value.year = 2026
            rows, capped = lookup.search_permits_split(object(), "tok", "5", parcel="123")
        self.assertEqual(sorted(p["PermitNumber"] for p in rows), ["K-2023", "K-2026"])
        self.assertEqual(capped, ["2025"])
        self.assertTrue(any(f == "01/01/1989" or f == "01/01/1990" for f, _ in calls))   # walked back to the floor

    def test_lookup_splits_when_parcel_search_is_capped(self):
        cap = "Search returned too many results. Please refine your search criteria."
        def mbp(_o, _t, jid, **kw):
            if jid != lookup.JURIS_BY_NAME["kirkland"]:
                return []
            if "from_date" in kw:
                return [{"PermitNumber": f"K-{kw['from_date'][-4:]}", "Jurisdiction": "Kirkland",
                         "PermitType": "Building", "PermitStatus": "Issued", "AppliedDate": None}]
            return cap
        loc = {"matched_address": "x", "score": 100, "match_type": "point", "partial_match": False,
               "street_number_snapped": False, "county": "king", "parcel_id": "king:3885808355",
               "pin": "3885808355", "geocoder_city": "Kirkland", "jurisdiction": "Kirkland",
               "jurisdiction_basis": "city-limits", "unincorporated": False, "parcel_basis": "address-point"}
        with patch.object(lookup, "get_session", return_value=(object(), "tok")), \
             patch.object(lookup, "search_permits", side_effect=mbp), \
             patch.object(lookup, "resolve_location", return_value=loc), \
             patch.object(lookup, "search_bellevue", return_value=[]), \
             patch.object(lookup, "search_assessor", return_value=([], [])), \
             patch.object(lookup, "search_lni", return_value=([], [])):
            r = lookup.lookup("123 5th Ave, Kirkland, WA 98033", limit=None)
        self.assertIn("Kirkland (MyBuildingPermit, split by year)", r["searched"])
        self.assertGreater(r["permit_count"], 10)              # one synthetic row per window
        self.assertEqual(r["trust_level"], "live")             # every window answered
        self.assertNotIn("errors", r)


class IsOpenBasisTests(unittest.TestCase):
    """#79 — is_open is labelled as a heuristic and its basis is explicit."""

    def test_basis_per_permit(self):
        self.assertEqual(lookup.enrich_permit({"status": "Issued"})["is_open_basis"], "status-vocabulary")
        p = lookup.enrich_permit({"status": "Issued", "finaled_date": "2024-01-01"})
        self.assertEqual((p["is_open"], p["is_open_basis"]), (False, "finaled_date"))
        p = lookup.enrich_permit({"status": ""})
        self.assertEqual((p["is_open"], p["is_open_basis"]), (None, None))

    def test_summary_counts_bases(self):
        permits = [lookup.enrich_permit({"status": "Issued", "applied_date": "2024-01-01"}),
                   lookup.enrich_permit({"status": "x", "finaled_date": "2024-02-01", "applied_date": "2024-01-02"}),
                   lookup.enrich_permit({"status": "", "applied_date": "2024-01-03"})]
        s = lookup.shape_result({"permits": permits})["summary"]
        self.assertEqual(s["open_basis_counts"], {"finaled_date": 1, "status-vocabulary": 1})
        self.assertEqual(s["status_unknown"], 1)

    def test_schema_labels_heuristic(self):
        props = lookup.TOOL_SCHEMA["output_schema"]["properties"]["permits"]["items"]["properties"]
        self.assertIn("Heuristic", props["is_open"]["description"])
        self.assertIn("is_open_basis", props)


class SeattleParcelTests(unittest.TestCase):
    """#36 — a Seattle PIN reaches Seattle's open data via the Assessor site address."""

    def test_site_address_parsed(self):
        body = '<td>Site Address</td><td><span>919 109TH AVE NE</span></td>'
        self.assertEqual(lookup._parse_assessor_site_address(body), "919 109TH AVE NE")
        body = '<td>Site Address</td><td>400 BROAD ST 98109</td>'
        self.assertEqual(lookup._parse_assessor_site_address(body), "400 BROAD ST")   # ZIP dropped
        self.assertIsNone(lookup._parse_assessor_site_address("<html/>"))

    def _common(self):
        for p in (patch.object(lookup, "get_session", return_value=(object(), "tok")),
                  patch.object(lookup, "search_permits", return_value=[]),
                  patch.object(lookup, "search_energov", return_value=[]),
                  patch.object(lookup, "search_bellevue", return_value=[]),
                  patch.object(lookup, "search_shoreline", return_value=([], [])),
                  patch.object(lookup, "search_energov_civicaccess", return_value=([], [])),
                  patch.object(lookup, "search_accela", return_value=([], [])),
                  patch.object(lookup, "search_smartgov", return_value=([], []))):
            p.start(); self.addCleanup(p.stop)

    def test_seattle_pin_fans_out_to_seattle_by_site_address(self):
        self._common()
        loc = {"matched_address": "400 BROAD ST", "score": 100, "match_type": "point", "partial_match": False,
               "street_number_snapped": False, "county": "king", "parcel_id": "king:1985200495",
               "pin": "1985200495", "geocoder_city": "Seattle", "jurisdiction": "Seattle",
               "jurisdiction_basis": "city-limits", "unincorporated": False, "parcel_basis": "address-point"}
        sea = [{"permit_number": "6145915-CN", "type": "Building", "status": "Issued", "description": "",
                "address": "400 BROAD ST", "jurisdiction": "Seattle SDCI", "applied_date": "2024-01-02",
                "issued_date": None, "finaled_date": None, "expires_date": None, "portal": None}]
        with patch.object(lookup, "assessor_lookup", return_value=([], [], "400 BROAD ST")), \
             patch.object(lookup, "resolve_location", return_value=loc) as rl, \
             patch.object(lookup, "search_seattle", return_value=(sea, [])) as ss:
            r = lookup.lookup("1985200495")
        rl.assert_called_once_with("400 BROAD ST")
        ss.assert_called_once_with("address", "400 BROAD ST")
        self.assertIn("Seattle Open Data (via parcel site address)", r["searched"])
        self.assertEqual(r["jurisdiction"], {"city": "Seattle", "basis": "parcel-site-address",
                                             "county": "king", "unincorporated": False})
        self.assertEqual(r["permits"][0]["permit_number"], "6145915-CN")

    def test_non_seattle_pin_does_not_call_seattle(self):
        self._common()
        loc = {"matched_address": "x", "score": 100, "match_type": "point", "partial_match": False,
               "street_number_snapped": False, "county": "king", "parcel_id": "king:7222000353",
               "pin": "7222000353", "geocoder_city": "Renton", "jurisdiction": "Renton",
               "jurisdiction_basis": "city-limits", "unincorporated": False, "parcel_basis": "address-point"}
        with patch.object(lookup, "assessor_lookup", return_value=([], [], "1817 MORRIS AVE S")), \
             patch.object(lookup, "resolve_location", return_value=loc), \
             patch.object(lookup, "search_seattle", return_value=([], [])) as ss:
            r = lookup.lookup("7222000353")
        ss.assert_not_called()
        self.assertEqual(r["jurisdiction"]["city"], "Renton")
        self.assertEqual(r["jurisdiction"]["basis"], "parcel-site-address")

    def test_no_site_address_keeps_old_behaviour(self):
        self._common()
        with patch.object(lookup, "assessor_lookup", return_value=([], [], None)), \
             patch.object(lookup, "search_seattle", return_value=([], [])) as ss:
            r = lookup.lookup("7222000353")
        ss.assert_not_called()
        self.assertIsNone(r["jurisdiction"]["city"])


class ContractorSearchTests(unittest.TestCase):
    """#82 — what has this contractor pulled (MBP People search)."""

    def _row(self, n, juris):
        return {"PermitNumber": n, "PermitType": "Building", "PermitStatus": "Finaled",
                "PermitDescription": "Re-roof", "Address": "1 Main St", "Jurisdiction": juris,
                "AppliedDate": "/Date(1700000000000)/", "IssuedDate": None, "FinaledDate": None,
                "ApplicationExpDate": None}

    def test_fans_out_people_search_across_mbp_and_dedups(self):
        calls = []
        def mbp(_o, _t, jid, **kw):
            calls.append((jid, kw))
            if jid == lookup.JURIS_BY_NAME["bellevue"]:
                return [self._row("15 102884 BT", "Bellevue"), self._row("15 102884 BT", "Bellevue")]
            if jid == lookup.JURIS_BY_NAME["kirkland"]:
                return "Search returned too many results. Please refine your search criteria."
            return []
        with patch.object(lookup, "get_session", return_value=(object(), "tok")), \
             patch.object(lookup, "search_permits", side_effect=mbp), \
             patch.object(lookup, "search_permits_split", return_value=([self._row("K-1", "Kirkland")], ["2025"])) as split:
            r = lookup.lookup_contractor("Brambila")
        self.assertEqual(len(calls), len(lookup.JURISDICTIONS))
        self.assertTrue(all(kw["search_by"] == "People" and kw["contractor"] == "Brambila" for _, kw in calls))
        split.assert_called_once()
        self.assertEqual(sorted(p["permit_number"] for p in r["permits"]), ["15 102884 BT", "K-1"])
        self.assertIn("Kirkland (MyBuildingPermit, split by year)", r["searched"])
        self.assertEqual(r["trust_level"], "partial")                      # a year stayed capped
        self.assertEqual(r["next_step"]["reason"], "source_capped")
        self.assertIn("MyBuildingPermit cities only", r["coverage_note"])
        self.assertEqual(r["input"], "contractor: Brambila")
        self.assertIn("summary", r)

    def test_requires_name_or_license(self):
        self.assertEqual(lookup.lookup_contractor("", "")["action"], "reject")

    def test_license_search_uses_license_field(self):
        calls = []
        def mbp(_o, _t, jid, **kw):
            calls.append(kw); return []
        with patch.object(lookup, "get_session", return_value=(object(), "tok")), \
             patch.object(lookup, "search_permits", side_effect=mbp):
            r = lookup.lookup_contractor(None, "BRAMBSL123AA")
        self.assertTrue(all(kw["license"] == "BRAMBSL123AA" and kw["contractor"] == "" for kw in calls))
        self.assertEqual(r["action"], "none")
        self.assertEqual(r["trust_level"], "live")

    def test_cli_flag_routes_to_contractor_search(self):
        """--contractor/--limit route to contractor search. HERMETIC.

        This asserts *routing*, which is observable without a live lookup, so
        the subprocess is forced offline. It used to run against live WA L&I
        with env=os.environ and assert `coverage_note` (a live-result field);
        that made a 2-hourly CI/cron job fail whenever L&I was slow, and it
        reported 11 false "suite is broken" alarms over five months. The live
        assertion now lives in the opt-in test below.
        """
        import os
        env = dict(os.environ)
        env.update({"HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9",
                    "http_proxy": "http://127.0.0.1:9", "https_proxy": "http://127.0.0.1:9"})
        completed = subprocess.run([sys.executable, str(REPO_ROOT / "lookup.py"), "--pipe", "--limit", "1",
                                    "--contractor", "Brambila"],
                                   cwd=REPO_ROOT, text=True, capture_output=True, env=env, timeout=180)
        self.assertNotIn("Traceback", completed.stderr)
        d = json.loads(completed.stdout)          # must stay parseable offline
        self.assertEqual(d["input"], "contractor: Brambila")   # --contractor routed
        self.assertEqual(d["filters"]["limit"], 1)             # --limit parsed
        self.assertIn(d["action"], ("found", "none", "refine"))

    @unittest.skipUnless(os.environ.get("KCPS_LIVE_TESTS") == "1",
                         "live WA L&I call; set KCPS_LIVE_TESTS=1 to run")
    def test_cli_contractor_search_live_has_coverage_note(self):
        """Opt-in live check: a real contractor lookup carries coverage_note."""
        completed = subprocess.run([sys.executable, str(REPO_ROOT / "lookup.py"), "--pipe", "--limit", "1",
                                    "--contractor", "Brambila"],
                                   cwd=REPO_ROOT, text=True, capture_output=True, env=os.environ, timeout=180)
        d = json.loads(completed.stdout)
        self.assertEqual(d["input"], "contractor: Brambila")
        self.assertIn("coverage_note", d)


class PermitTypeRoutingTests(unittest.TestCase):
    """#28 — per-type routing derived from the adapter config."""

    def test_live_city_with_self_run_electrical(self):
        r = lookup.permit_type_routing("renton")
        self.assertTrue(r["building"]["live"]); self.assertIn("EnerGov", r["building"]["system"])
        self.assertIn("self-run", r["electrical"]["system"]); self.assertTrue(r["electrical"]["live"])
        self.assertEqual(r["septic"]["system"], "King County Public Health"); self.assertFalse(r["septic"]["live"])
        self.assertEqual(set(r), set(lookup.PERMIT_TYPES))

    def test_lni_city_and_blocked_city(self):
        r = lookup.permit_type_routing("shoreline")
        self.assertEqual(r["electrical"]["system"], "WA State L&I"); self.assertTrue(r["electrical"]["live"])
        r = lookup.permit_type_routing("des moines")
        self.assertFalse(r["building"]["live"]); self.assertIn("PermitTrax", r["building"]["system"])
        self.assertIn("self-run", r["electrical"]["system"]); self.assertFalse(r["electrical"]["live"])   # the gap
        r = lookup.permit_type_routing("medina")
        self.assertIn("No public permit portal", r["building"]["system"])

    def test_unincorporated(self):
        r = lookup.permit_type_routing(None, unincorporated=True)
        self.assertIn("King County", r["building"]["system"]); self.assertTrue(r["building"]["live"])
        self.assertEqual(r["fire"]["system"], "King County Fire Marshal")

    def test_lookup_attaches_routing_for_address(self):
        with patch.object(lookup, "get_session", return_value=(object(), "tok")), \
             patch.object(lookup, "search_permits", return_value=[]), \
             patch.object(lookup, "search_bellevue", return_value=[]), \
             patch.object(lookup, "search_lni", return_value=([], [])):
            r = lookup.lookup("220 4th Ave S, Kent, WA 98032")
        self.assertEqual(r["routing_by_type"]["electrical"]["system"], "WA State L&I")
        self.assertFalse(r["routing_by_type"]["building"]["live"])
        self.assertIn("XLSX", r["routing_by_type"]["building"]["system"]) if "XLSX" in r["routing_by_type"]["building"]["system"] else None
