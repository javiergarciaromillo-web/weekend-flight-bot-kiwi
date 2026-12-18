from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import List, Tuple
from datetime import date, datetime
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError


from src.holidays import is_free_day, is_morning_return_workday
from src.planner import allowed_pair

DEBUG_DIR = Path("debug")


def _safe_name(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_.-]+", "_", text)


def _build_google_flights_url(origin: str, destination: str, leg_date: str) -> str:
    return (
        "https://www.google.com/travel/flights/search"
        f"?hl=en&curr=EUR"
        f"&q=Flights%20from%20{origin}%20to%20{destination}%20on%20{leg_date}%20one%20way"
    )


def _click_if_present(page, selectors: list[str], timeout: int = 2500) -> bool:
    for selector in selectors:
        try:
            locator = page.locator(selector).first
            if locator.is_visible(timeout=timeout):
                locator.click(timeout=timeout)
                return True
        except Exception:
            pass
    return False


def _maybe_handle_google_interstitials(page) -> None:
    _click_if_present(
        page,
        [
            "button:has-text('Accept all')",
            "button:has-text('I agree')",
            "button:has-text('Aceptar todo')",
            "button:has-text('Acepto')",
            "button:has-text('Reject all')",
            "button:has-text('No thanks')",
            "button:has-text('Ahora no')",
            "button:has-text('Not now')",
        ],
        timeout=3000,
    )



def _search_via_flights_form(page, origin: str, destination: str, leg_date: date) -> bool:
    """Try the normal Google Flights form when the legacy q= URL is ignored.

    Fail closed if controls change or access is denied; never invent prices.
    """
    try:
        page.goto("https://www.google.com/travel/flights?hl=en&curr=EUR",
                  wait_until="domcontentloaded", timeout=25000)
        if urlparse(page.url).hostname == "consent.google.com":
            _maybe_handle_google_interstitials(page)
        trip = page.get_by_role("combobox", name=re.compile("round.trip|trip type", re.I))
        trip.first.click(timeout=3000)
        page.get_by_role("option", name=re.compile("one.way", re.I)).first.click(timeout=3000)
        for label, code in (("Where from", origin), ("Where to", destination)):
            field = page.get_by_role("combobox", name=re.compile(label, re.I)).first
            field.click(timeout=3000)
            field.fill(code, timeout=3000)
            page.get_by_role("option", name=re.compile(r"\b" + code + r"\b", re.I)).first.click(timeout=5000)
        departure = page.get_by_role("textbox", name=re.compile("departure|depart", re.I)).first
        departure.fill(leg_date.strftime("%b %d, %Y"), timeout=3000)
        departure.press("Enter", timeout=3000)
        page.get_by_role("button", name=re.compile("search", re.I)).last.click(timeout=5000)
        page.wait_for_timeout(2500)
        return "/travel/flights/search" in page.url
    except Exception as exc:
        print(f"[WARN] Google Flights form fallback unavailable: {type(exc).__name__}")
        return False


def _collect_page_text(page) -> str:
    try:
        return page.inner_text("body")
    except Exception:
        return ""


def _normalize_text(text: str) -> str:
    return (
        text.replace("\u202f", " ")
        .replace("\xa0", " ")
        .replace("–", "-")
        .replace("—", "-")
    )


def _parse_time_to_24h(value: str) -> datetime.time | None:
    value = value.strip().upper().replace("\u202f", " ").replace("\xa0", " ")
    value = value.replace("+1", "").strip()

    for fmt in ("%I:%M %p", "%H:%M"):
        try:
            return datetime.strptime(value, fmt).time()
        except ValueError:
            pass

    return None


def _departure_ok(leg_date: date, departure_time: str, leg_type: str | None = None,
                  arrival_time: str | None = None) -> bool:
    """Local-time eligibility; NCIA holiday weekdays are unrestricted.

    The Monday early-arrival option moves to the first working day after any
    consecutive holidays starting on Monday. The working eve of a Friday
    holiday block uses the normal after-work restriction.
    """
    dep = _parse_time_to_24h(departure_time)
    if dep is None:
        return False
    t = lambda value: datetime.strptime(value, '%H:%M').time()
    weekday = leg_date.weekday()
    if is_free_day(leg_date) and weekday < 6:
        return True
    if leg_type == 'outbound':
        if weekday == 4:
            return dep < t('08:00') or dep >= t('15:30')
        if weekday < 5:
            return dep >= t('17:00')
    if leg_type == 'inbound':
        if weekday == 6:
            return dep >= t('16:00')
        if is_morning_return_workday(leg_date):
            arr = _parse_time_to_24h(arrival_time or '')
            arrives_same_day = '+1' not in (arrival_time or '')
            return (arrives_same_day and arr is not None and dep < arr and arr < t('09:00')) or dep >= t('17:00')
        if weekday < 5:
            return dep >= t('17:00')
    return dep >= t('16:00')


def _canonical_airline_name(raw: str) -> str:
    raw_lower = raw.lower()

    if "vueling" in raw_lower:
        return "Vueling"
    if "transavia" in raw_lower:
        return "Transavia"
    if "klm" in raw_lower:
        return "KLM"
    if "british airways" in raw_lower:
        return "British Airways"
    if "swiss" in raw_lower:
        return "SWISS"

    return raw.strip()


def _is_time_line(text: str) -> bool:
    return re.fullmatch(
        r"\d{1,2}:\d{2}\s?(?:AM|PM)(?:\+1)?",
        text.strip(),
        flags=re.IGNORECASE,
    ) is not None


def _is_airline_line(text: str) -> bool:
    t = text.strip().lower()
    return any(
        x in t
        for x in [
            "vueling",
            "transavia",
            "klm",
            "british airways",
            "swiss",
        ]
    )


def _is_duration_line(text: str) -> bool:
    t = text.strip().lower()
    return re.fullmatch(r"\d+\s*hr(?:\s*\d+\s*min)?", t) is not None


def _is_route_line(text: str, origin: str, destination: str) -> bool:
    t = text.strip().upper().replace("–", "-").replace("—", "-")
    return t == f"{origin}-{destination}"


def _is_stops_line(text: str) -> bool:
    t = text.strip().lower()
    return t == "nonstop" or re.fullmatch(r"\d+ stops?", t) is not None


def _extract_price_from_line(text: str) -> float | None:
    # Consume the full numeric token; never read €20,000 as €20.00.
    m = re.search(r"([-+]?)€\s*([-+]?)\s*([0-9]{1,3}(?: [0-9]{3})+(?:[.,][0-9]{1,2})?(?![0-9.,])|[0-9][0-9.,]*)", text)
    if not m:
        return None
    left_sign, right_sign, amount = m.groups()
    amount = amount.replace(" ", "")
    if left_sign and right_sign:
        return None
    if re.fullmatch(r"[0-9]+(?:[.,][0-9]{1,2})?", amount):
        normalized = amount.replace(",", ".")
    else:
        grouped = re.fullmatch(r"([0-9]{1,3})([.,])([0-9]{3}(?:\2[0-9]{3})*)(?:([.,])([0-9]{1,2}))?", amount)
        if not grouped:
            return None
        first, separator, groups, decimal_separator, cents = grouped.groups()
        if decimal_separator == separator:
            return None
        normalized = first + groups.replace(separator, "") + ("." + cents if cents else "")
    return float((left_sign or right_sign) + normalized)


def _prepare_lines(page_text: str) -> list[str]:
    text = _normalize_text(page_text)
    lines = [line.strip() for line in text.splitlines()]
    return [line for line in lines if line]


def _extract_flight_blocks(page_text: str, origin: str, destination: str,
                           evidence: dict | None = None) -> list[dict]:
    lines = _prepare_lines(page_text)
    rows: list[dict] = []
    matching = incomplete = excluded_incomplete = unknown_route = other_route = 0

    i = 0
    while i < len(lines):
        current = lines[i]

        if not _is_time_line(current):
            i += 1
            continue

        dep_time = current.strip()

        j = i + 1
        if j < len(lines) and lines[j] == "-":
            j += 1

        if j >= len(lines) or not _is_time_line(lines[j]):
            i += 1
            continue

        arr_time = lines[j].strip()
        j += 1

        # The route/time/duration structure identifies a flight, including airlines
        # outside our preferences. Airline and stop preferences are applied later.
        # Otherwise a page containing only connecting flights looks like a failure.
        if j + 1 >= len(lines) or not _is_duration_line(lines[j + 1]):
            i += 1
            continue

        airline = _canonical_airline_name(lines[j])
        j += 1

        if j >= len(lines) or not _is_duration_line(lines[j]):
            i += 1
            continue

        duration = lines[j].strip()
        j += 1

        route_found = False
        route_line_seen = False
        stops_value = None
        price_value = None

        scan_limit = min(len(lines), j + 20)
        raw_block_lines = [dep_time, "-", arr_time, airline, duration]

        for k in range(j, scan_limit):
            # Never borrow a route or price from the following flight block.
            if _is_time_line(lines[k]):
                break
            raw_block_lines.append(lines[k])

            if re.fullmatch(r"[A-Z]{3}-[A-Z]{3}", lines[k]):
                route_line_seen = True
            if not route_found and _is_route_line(lines[k], origin, destination):
                route_found = True
                continue

            if route_found and stops_value is None and _is_stops_line(lines[k]):
                stops_value = lines[k].strip()
                continue

            if route_found and price_value is None:
                # Explicitly unavailable is terminal for this card; don't borrow
                # a date-grid, footer or nearby UI price shown after the label.
                if lines[k].casefold() == "price unavailable":
                    break
                maybe_price = _extract_price_from_line(lines[k])
                if maybe_price is not None:
                    price_value = maybe_price
                    break

        if route_found:
            matching += 1
            if stops_value is None or price_value is None:
                incomplete += 1
                # A confirmed connection cannot become an eligible nonstop just
                # because the provider omitted its price. Unknown stops still
                # block coverage, as does a missing price on any nonstop.
                stop_match = re.fullmatch(r"(\d+) stops?", (stops_value or "").casefold())
                if price_value is None and stop_match and int(stop_match[1]) > 0:
                    excluded_incomplete += 1
        elif route_line_seen:
            other_route += 1
        else:
            unknown_route += 1

        if route_found and stops_value is not None and price_value is not None:
            rows.append(
                {
                    "airline": airline,
                    "departure_time": dep_time,
                    "arrival_time": arr_time,
                    "duration": duration,
                    "stops": stops_value,
                    "price": price_value,
                    "raw_block": "\n".join(raw_block_lines),
                }
            )

        i += 1

    deduped: list[dict] = []
    seen: set[tuple] = set()

    for row in rows:
        key = (
            row["airline"],
            row["departure_time"],
            row["arrival_time"],
            row["stops"],
            row["price"],
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(row)

    if evidence is not None:
        evidence.update(card_count=matching, incomplete_cards=incomplete,
                        excluded_incomplete_cards=excluded_incomplete,
                        unknown_route_cards=unknown_route, other_route_cards=other_route)
    return deduped


def _filter_relevant_flights(
    rows: list[dict],
    leg_date: date,
    origin: str,
    destination: str,
    allow_klm_from_ams: bool = True,
    rejections: Counter | None = None,
) -> list[dict]:
    filtered: list[dict] = []

    for row in rows:
        airline = row["airline"].lower()

        airline_ok = airline in {"vueling", "transavia"}

        if allow_klm_from_ams and airline == "klm":
            airline_ok = origin == "AMS" or destination == "AMS"

        reason = None
        if not airline_ok:
            reason = "airline"
        elif row["stops"].lower() != "nonstop":
            reason = "stops"
        elif not _departure_ok(leg_date, row["departure_time"],
                               "outbound" if destination == "BCN" else "inbound",
                               row.get("arrival_time")):
            reason = "schedule"
        elif not (0 < row["price"] <= 2000):
            reason = "price_out_of_range"

        if reason is None:
            filtered.append(row)
        elif rejections is not None:
            rejections[reason] += 1

    filtered.sort(key=lambda r: (r["price"], r["departure_time"]))
    return filtered


def _save_debug(
    page,
    safe_label: str,
    url: str,
    response_status: str,
    page_text: str,
    parsed_rows: list[dict],
    filtered_rows: list[dict],
) -> None:
    final_url = page.url
    page_title = page.title()

    screenshot_path = DEBUG_DIR / f"{safe_label}.png"
    html_path = DEBUG_DIR / f"{safe_label}.html"
    txt_path = DEBUG_DIR / f"{safe_label}.txt"

    page.screenshot(path=str(screenshot_path), full_page=True)
    html_path.write_text(page.content(), encoding="utf-8")

    log_lines = [
        f"REQUEST_URL: {url}",
        f"FINAL_URL: {final_url}",
        f"TITLE: {page_title}",
        f"HTTP_STATUS: {response_status}",
        "",
        "=== PARSED ROWS ===",
    ]

    if parsed_rows:
        for row in parsed_rows:
            log_lines.append(
                f"{row['airline']} | {row['departure_time']} - {row['arrival_time']} | "
                f"{row['stops']} | €{row['price']}"
            )
    else:
        log_lines.append("<none>")

    log_lines.extend(["", "=== FILTERED ROWS ==="])

    if filtered_rows:
        for row in filtered_rows:
            log_lines.append(
                f"{row['airline']} | {row['departure_time']} - {row['arrival_time']} | "
                f"{row['stops']} | €{row['price']}"
            )
    else:
        log_lines.append("<none>")

    log_lines.extend(["", "=== PAGE TEXT ===", page_text[:30000]])

    txt_path.write_text("\n".join(log_lines), encoding="utf-8")


class LegSearchError(Exception):
    """Fixed diagnostic codes only; no provider content in report artifacts."""
    def __init__(self, reason, status="failed", retryable=False):
        super().__init__(reason)
        self.reason = reason
        self.status = status
        self.retryable = retryable


def _read_evidence(page, text, origin, destination, leg_date):
    parsed_url = urlparse(page.url)
    hostname = (parsed_url.hostname or "").lower()
    lines = {line.casefold() for line in _prepare_lines(text)}
    if (parsed_url.path.startswith("/sorry/") or
            lines & {"our systems have detected unusual traffic from your computer network",
                     "verify that you're not a robot", "access denied"}):
        raise LegSearchError("provider_denied", "provider_denied")
    if hostname == "consent.google.com":
        raise LegSearchError("provider_interstitial", "provider_denied")
    # Google sometimes returns the generic Flights homepage with HTTP 200 even
    # when the URL contains a route/date query. This is not an empty itinerary.
    # Do not retry hundreds of dates or silently publish zero fresh fares.
    if ("find cheap flights worldwide & book your ticket" in page.title().casefold()
            and "find cheap flights to anywhere" in text.casefold()
            and "find the cheapest days to fly" in text.casefold()):
        raise LegSearchError("provider_search_landing_page", "failed", retryable=False)
    explicit_query = parse_qs(parsed_url.query).get("q", [""])[0]
    explicit = re.search(r"\bfrom\s+([A-Z]{3})\s+to\s+([A-Z]{3})\s+on\s+(\d{4}-\d{2}-\d{2})\b",
                         explicit_query, re.I)
    if explicit and tuple(value.upper() for value in explicit.groups()) != (
            origin, destination, leg_date.isoformat()):
        raise LegSearchError("route_or_date_mismatch")
    if lines & {"this date is not available for booking yet", "flights are not yet available for this date",
                "booking is not yet open for this date"}:
        raise LegSearchError("booking_not_open", "not_yet_available")
    evidence = {}
    rows = _extract_flight_blocks(text, origin=origin, destination=destination, evidence=evidence)
    provider_error = bool(lines & {"oops, something went wrong", "oops, something went wrong.",
                                   "algo salió mal", "algo salió mal."})
    evidence["provider_results_error"] = provider_error
    explicit_empty = (not provider_error and not (evidence["card_count"] or evidence["other_route_cards"] or
                           evidence["unknown_route_cards"]) and
                      bool(lines & {"no flights found", "no flights found.",
                                    "no flights match your search", "no flights match your search."}))
    loading = bool(lines & {"loading flights", "loading flights...", "searching for flights..."})
    return rows, evidence, explicit_empty, loading


def _run_one_leg_search(
    page,
    origin: str,
    destination: str,
    leg_date: date,
    weekend_outbound: date,
    weekend_inbound: date,
    allow_klm_from_ams: bool = True,
    coverage: dict | None = None,
) -> list[dict]:
    label = (
        f"{origin}_{destination}_{leg_date.isoformat()}_"
        f"{weekend_outbound.isoformat()}_{weekend_inbound.isoformat()}"
    )
    safe_label = _safe_name(label)

    url = _build_google_flights_url(
        origin=origin,
        destination=destination,
        leg_date=leg_date.isoformat(),
    )

    print(f"[INFO] Opening {url}")

    response = page.goto(url, wait_until="domcontentloaded", timeout=25000)
    if response and response.status >= 400:
        code = response.status
        if code in {401, 403, 429}:
            raise LegSearchError("provider_http_denied", "provider_denied")
        raise LegSearchError("provider_http_error", retryable=code == 408 or 500 <= code <= 599)

    # Google may ignore the legacy q= query and show the generic homepage.
    if ("find cheap flights worldwide & book your ticket" in page.title().casefold()
            and "find cheap flights to anywhere" in _collect_page_text(page).casefold()):
        if _search_via_flights_form(page, origin, destination, leg_date):
            response = None
    # Only dismiss Google's ordinary consent dialog. Never attempt access
    # after a denial or solve a bot/interstitial challenge.
    if urlparse(page.url).hostname == "consent.google.com":
        _maybe_handle_google_interstitials(page)
        page.wait_for_timeout(1000)
    previous = None
    consistent_samples = 0
    stable = False
    for poll in range(7):
        page_text = _collect_page_text(page)
        parsed_rows, evidence, explicit_empty, loading = _read_evidence(
            page, page_text, origin, destination, leg_date)
        unresolved = evidence["incomplete_cards"] - evidence["excluded_incomplete_cards"]
        ready = not loading and not evidence["provider_results_error"] and (explicit_empty or (
            evidence["card_count"] > 0 and not unresolved and not evidence["unknown_route_cards"]
            and not evidence["other_route_cards"]))
        signature = (tuple((r["airline"], r["departure_time"], r["arrival_time"], r["stops"], r["price"])
                           for r in parsed_rows), tuple(evidence.values()), explicit_empty)
        consistent_samples = ((consistent_samples + 1) if signature == previous else 1) if ready else 0
        if consistent_samples >= 3:
            stable = True
            break
        previous = signature if ready else None
        if poll < 6:
            if evidence["card_count"]:
                try:
                    page.mouse.wheel(0, 3000)
                except Exception:
                    pass
            page.wait_for_timeout(1250)
    rejections = Counter()
    filtered_rows = _filter_relevant_flights(
        rows=parsed_rows,
        leg_date=leg_date,
        origin=origin,
        destination=destination,
        allow_klm_from_ams=allow_klm_from_ams,
        rejections=rejections,
    )

    if coverage is not None:
        coverage.update(evidence, parsed_count=len(parsed_rows), matched_count=len(filtered_rows),
                        rejections=dict(rejections))
    # A diagnostic capture failure must never turn a readable quote into a failed query.
    try:
        _save_debug(
            page=page,
            safe_label=safe_label,
            url=url,
            response_status=str(response.status if response else "unknown"),
            page_text=page_text,
            parsed_rows=parsed_rows,
            filtered_rows=filtered_rows,
        )
    except Exception:
        print("[WARN] Could not save local flight debug capture")
    if explicit_empty and stable:
        if coverage is not None:
            coverage["result_reason"] = "provider_empty"
        return []
    if not stable and evidence["provider_results_error"]:
        raise LegSearchError("provider_results_error", retryable=True)
    if not stable and (evidence["card_count"] or evidence["unknown_route_cards"]):
        raise LegSearchError("incomplete_or_unstable_cards", "partial", retryable=True)
    if not stable and evidence["other_route_cards"]:
        raise LegSearchError("route_or_date_mismatch")
    if not stable:
        raise LegSearchError("no_parsed_flights", retryable=True)
    if not filtered_rows and coverage is not None:
        coverage["result_reason"] = "no_compatible_flights"

    results: list[dict] = []

    for row in filtered_rows:
        results.append(
            {
                "origin": origin,
                "destination": destination,
                "outbound": weekend_outbound,
                "inbound": weekend_inbound,
                "leg_date": leg_date,
                "leg_type": "outbound" if destination == "BCN" else "inbound",
                "airline": row["airline"],
                "outbound_departure": row["departure_time"],
                "outbound_arrival": row["arrival_time"],
                "inbound_departure": "N/A",
                "inbound_arrival": "N/A",
                "outbound_flight_no": "N/A",
                "inbound_flight_no": "N/A",
                "price": row["price"],
                "source_url": page.url,
                "page_title": page.title(),
                "raw_text": row["raw_block"],
            }
        )

    return results


def _bind_leg(rows, outbound, inbound):
    """Apply trip-specific constraints to a verified route/date observation."""
    if not allowed_pair(outbound, inbound):
        return []
    return [dict(row, outbound=outbound, inbound=inbound) for row in rows
            if _departure_ok(row['leg_date'], row['outbound_departure'], row['leg_type'],
                             row.get('outbound_arrival'))]


def recover_failed_queries(pairs, rows, diagnostics, later_rows, later_diagnostics):
    """Reuse successful learning queries while retaining route/airline filters."""
    recovered = {key for key, status in diagnostics.items()
                 if status in {'failed', 'partial'} and later_diagnostics.get(key) in {'ok', 'filtered_empty'}}
    if not recovered:
        return rows
    # Learning repeats a leg across combinations. Deduplicate before rebinding.
    candidates = {}
    for row in later_rows:
        key = (row['origin'], row['destination'], row['leg_date'])
        airline = row['airline'].lower()
        airline_ok = (airline in {'vueling', 'transavia'}
                      or (airline == 'klm' and 'AMS' in key[:2]))
        if key in recovered and airline_ok:
            identity = (row['airline'], row['outbound_departure'], row['outbound_arrival'], row['price'])
            candidates.setdefault(key, {})[identity] = row
    result = list(rows)
    for key in recovered:
        flights = list(candidates.get(key, {}).values())
        diagnostics[key] = 'ok' if flights else 'filtered_empty'
        print(f"[INFO] Recovered {key[0]}->{key[1]} {key[2]} from learning observations")
        for outbound, inbound in pairs:
            if key[2] == (outbound if key[1] == 'BCN' else inbound):
                result.extend(_bind_leg(flights, outbound, inbound))
    return result


def search_google_flights(
    pairs: List[Tuple[date, date]],
    allow_klm_from_ams: bool = True,
    diagnostics: dict | None = None,
    coverage: dict | None = None,
) -> list[dict]:
    pairs = [pair for pair in pairs if allowed_pair(*pair)]
    DEBUG_DIR.mkdir(parents=True, exist_ok=True)

    results: list[dict] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
            ],
        )

        context = browser.new_context(
            locale="en-GB",
            timezone_id="Europe/Madrid",
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/122.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1440, "height": 2600},
        )

        page = context.new_page()

        cache = {}
        statuses = {}
        retryable = {}
        queries = {}
        blocked = False
        for weekend_outbound, weekend_inbound in pairs:
            for airport in ["AMS", "RTM"]:
                for origin, destination, leg_date in (
                    (airport, "BCN", weekend_outbound),
                    ("BCN", airport, weekend_inbound),
                ):
                    queries.setdefault((origin, destination, leg_date), (weekend_outbound, weekend_inbound))

        def query(key, attempt):
            nonlocal blocked
            origin, destination, leg_date = key
            outbound, inbound = queries[key]
            if blocked:
                # Do not probe more dates after a provider explicitly denies access.
                if key not in statuses:
                    cache[key] = []
                    statuses[key] = "provider_denied"
                    retryable[key] = False
                    if coverage is not None:
                        coverage[key] = {"attempts": 0, "failure_reason": "provider_denied"}
                return
            observation = {"attempts": attempt}
            attempt_page = page if attempt == 1 else None
            try:
                if attempt_page is None:
                    attempt_page = context.new_page()
                leg_rows = _run_one_leg_search(
                    attempt_page, origin, destination, leg_date, outbound, inbound,
                    allow_klm_from_ams=allow_klm_from_ams,
                    coverage=observation,
                )
                cache[key] = leg_rows
                statuses[key] = "ok" if leg_rows else "filtered_empty"
                retryable[key] = False
                if attempt > 1:
                    print(f"[INFO] Recovered {origin}->{destination} {leg_date} on attempt {attempt}")
            except Exception as e:
                cache[key] = []
                statuses[key] = "failed"
                retryable[key] = False
                if isinstance(e, LegSearchError):
                    statuses[key] = e.status
                    blocked = e.status == "provider_denied"
                    retryable[key] = e.retryable
                    observation["failure_reason"] = e.reason
                elif isinstance(e, PlaywrightTimeoutError):
                    retryable[key] = True
                    observation["failure_reason"] = "timeout"
                else:
                    observation["failure_reason"] = "search_error"
                print(f"[ERROR] Search {origin}->{destination} {leg_date} attempt {attempt}/3: "
                      f"{observation['failure_reason']}")
            finally:
                if attempt > 1 and attempt_page is not None:
                    try:
                        attempt_page.close()
                    except Exception:
                        print("[WARN] Could not close flight retry page")
            if coverage is not None:
                coverage[key] = observation

        for key in queries:
            query(key, 1)
        # Retry once the other dates have been visited, rather than hammering
        # the same failing page. Never retry a verified filtered-empty result.
        for attempt, delay_ms in [(2, 2000), (3, 5000)]:
            if blocked:
                break
            failed = [key for key in queries if retryable[key]]
            if not failed:
                break
            page.wait_for_timeout(delay_ms)
            for key in failed:
                query(key, attempt)

        if diagnostics is not None:
            diagnostics.update(statuses)
        # Build combinations only after retries, so every trip sharing a
        # recovered route/date receives the same final observation.
        for outbound, inbound in pairs:
            for airport in ["AMS", "RTM"]:
                for key in [(airport, "BCN", outbound), ("BCN", airport, inbound)]:
                    results.extend(_bind_leg(cache[key], outbound, inbound))

        context.close()
        browser.close()

    results.sort(
        key=lambda r: (
            r["outbound"],
            r["inbound"],
            r["leg_type"],
            r["origin"],
            r["destination"],
            r["price"],
            r["outbound_departure"],
        )
    )

    return results
