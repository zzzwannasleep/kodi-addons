# -*- coding: utf-8 -*-
"""Access/delivery dual-domain resolution and 5-step speedtest selection."""
import math
import time
import urllib.parse

from resources.lib import config, i18n, state
from resources.lib.constants import API_PREFIX, SPEED_TEST_SIZES
from resources.lib.errors import DomainError, NetworkError, NotFoundError

_CHUNK_SIZE = 65536  # 64 KiB
_WINDOW_SEC = 0.25


def _quote_seg(val):
    return urllib.parse.quote(str(val), safe="")


def _sort_domains(items):
    return sorted(
        [d for d in (items or []) if isinstance(d, dict) and d.get("id")],
        key=lambda d: (d.get("sort_order", 0), str(d.get("name") or "")),
    )


def list_access_domains(client):
    """Fetch available playback lines (access domains) with bootstrap fallback."""
    bootstrap = config.get_bootstrap_domain()
    current = client.access_domain
    try:
        raw = client.get("%s/playback/domains" % API_PREFIX, auth=True, retry=True)
    except NetworkError:
        if bootstrap and bootstrap != current:
            i18n.log("Access domain unreachable; falling back to bootstrap domain")
            raw = client.get(
                "%s/playback/domains" % API_PREFIX,
                auth=True,
                retry=True,
                base_url=bootstrap,
            )
        else:
            raise

    domains = _sort_domains(raw if isinstance(raw, list) else [])
    cache = state.get_domain_cache()
    cache["schema_version"] = 1
    cache["bootstrap_url"] = bootstrap or current
    cache["domains_cache"] = domains
    cache["updated_at"] = int(time.time())
    state.save_domain_cache(cache)
    return domains


def list_delivery_domains(client):
    """Return selectable playback lines that resolve to delivery domains."""
    return list_access_domains(client)


def _persist_selected_domain(domain):
    cache = state.get_domain_cache()
    cache["schema_version"] = 1
    cache["selected_domain_id"] = str(domain["id"])
    cache["selected_domain_name"] = str(domain.get("name") or "")
    cache["access_domain"] = config.normalize_base_url(domain.get("domain") or "")
    cache["updated_at"] = int(time.time())
    state.save_domain_cache(cache)


def resolve_delivery_domain(client, domain_id, _allow_refresh=True):
    """Resolve a playback line ID to its active Delivery Domain URL via GET.

    REDLINE: GET /api/v1/stream/playback/domains/{domain_id}/resolve (not POST).
    Auto-refreshes domain list once on HTTP 404.
    """
    dom_id = str(domain_id or "").strip()
    if not dom_id:
        raise DomainError("Playback domain_id is required")

    path = "%s/playback/domains/%s/resolve" % (API_PREFIX, _quote_seg(dom_id))
    try:
        data = client.get(path, auth=True, retry=True)
    except NotFoundError:
        if not _allow_refresh:
            raise DomainError("Playback domain %s not found" % dom_id, status_code=404)
        i18n.log("Playback domain 404; refreshing domain list")
        domains = list_access_domains(client)
        if not domains:
            raise DomainError("No playback domains available")
        matched = None
        for d in domains:
            if str(d.get("id")) == dom_id:
                matched = d
                break
        target = matched or domains[0]
        _persist_selected_domain(target)
        access = config.normalize_base_url(target.get("domain") or "")
        if access:
            client.access_domain = access
        return resolve_delivery_domain(client, target["id"], _allow_refresh=False)

    delivery = ""
    if isinstance(data, dict):
        delivery = config.normalize_base_url(data.get("domain") or "")
    if not delivery:
        raise DomainError("Resolve response did not contain a delivery domain")
    return delivery


def _valid_size_mib(size_mib=None):
    val = size_mib
    if val is None:
        val = config.get_int("speed_test_size", 32)
    try:
        val = int(val)
    except (ValueError, TypeError):
        val = 32
    return val if val in SPEED_TEST_SIZES else 32


def _compute_stability(samples):
    """Return a stability score in (0, 1] from throughput window samples."""
    if not samples:
        return 0.0
    if len(samples) == 1:
        return 1.0
    mean = sum(samples) / float(len(samples))
    if mean <= 0:
        return 0.0
    variance = sum((x - mean) ** 2 for x in samples) / float(len(samples))
    cv = math.sqrt(variance) / mean
    return max(0.0, min(1.0, 1.0 / (1.0 + cv)))


def run_domain_speedtest(client, domain, size_mib=None, progress_cb=None):
    """Run the official 5-step speedtest for a single playback domain.

    Steps:
      0. Resolve delivery domain (GET /playback/domains/{id}/resolve)
      1. Exit probe & latency (GET {media}/speed-test/network-info)
      2. Create session (POST {media}/speed-test/session)
      3. Streaming download (GET {media}/speed-test/download) -> throughput & stability
      4. Report result (POST {media}/speed-test/report) - non-fatal on failure
    """
    dom_id = str(domain["id"])
    dom_name = str(domain.get("name") or dom_id)
    size = _valid_size_mib(size_mib)

    def _notify(pct, msg):
        if callable(progress_cb):
            res = progress_cb(pct, msg)
            if res is False:
                return False
        return True

    if not _notify(5, "%s: resolving delivery domain" % dom_name):
        return {"domain_id": dom_id, "name": dom_name, "canceled": True}

    # Step 0: resolve delivery domain using this line's access domain
    line_access = config.normalize_base_url(domain.get("domain") or "") or client.access_domain
    prev_access = client.access_domain
    try:
        if line_access:
            client.access_domain = line_access
        media_base = resolve_delivery_domain(client, dom_id)
    finally:
        if prev_access:
            client.access_domain = prev_access

    # Step 1: network-info (latency + exit info)
    if not _notify(15, "%s: probing network info" % dom_name):
        return {"domain_id": dom_id, "name": dom_name, "canceled": True}
    t0 = time.monotonic()
    net_info = client.get(
        "%s/speed-test/network-info" % API_PREFIX,
        auth=True,
        retry=False,
        base_url=media_base,
    ) or {}
    latency_ms = round((time.monotonic() - t0) * 1000.0, 1)

    # Step 2: create speedtest session (size_mib)
    if not _notify(25, "%s: creating speedtest session" % dom_name):
        return {"domain_id": dom_id, "name": dom_name, "canceled": True}
    sess = client.post(
        "%s/speed-test/session" % API_PREFIX,
        body={"parent_domain_id": dom_id, "size_mib": size},
        auth=True,
        retry=False,
        base_url=media_base,
    ) or {}
    session_id = str(sess.get("session_id") or "")
    report_token = str(sess.get("report_token") or "")
    if not session_id or not report_token:
        raise DomainError("Speedtest session response missing session_id or report_token")

    # Step 3: streaming download (size_mb query param)
    dl_url = "%s%s/speed-test/download?session_id=%s&size_mb=%d" % (
        media_base,
        API_PREFIX,
        urllib.parse.quote(session_id, safe=""),
        size,
    )
    resp = client.open_raw(
        "GET",
        dl_url,
        headers={
            "Authorization": client.token,
            "Accept-Encoding": "identity",
        },
        timeout=max(30, client.timeout),
    )

    expected_bytes = size * 1024 * 1024
    try:
        cl_hdr = resp.headers.get("Content-Length")
        if cl_hdr:
            expected_bytes = int(cl_hdr)
    except Exception:
        pass

    total_bytes = 0
    window_bytes = 0
    window_samples = []
    peak_mbps = 0.0
    canceled = False

    t_start = time.monotonic()
    t_win = t_start
    try:
        while True:
            chunk = resp.read(_CHUNK_SIZE)
            if not chunk:
                break
            n = len(chunk)
            total_bytes += n
            window_bytes += n
            now = time.monotonic()
            win_dt = now - t_win
            if win_dt >= _WINDOW_SEC:
                win_mbps = (window_bytes * 8.0) / (win_dt * 1000000.0)
                window_samples.append(win_mbps)
                if win_mbps > peak_mbps:
                    peak_mbps = win_mbps
                window_bytes = 0
                t_win = now
                pct = 25 + int(min(1.0, total_bytes / float(max(1, expected_bytes))) * 65)
                if not _notify(pct, "%s: %.1f Mbps" % (dom_name, win_mbps)):
                    canceled = True
                    break
    finally:
        try:
            resp.close()
        except Exception:
            pass

    if canceled or (expected_bytes > 0 and total_bytes < expected_bytes):
        return {
            "domain_id": dom_id,
            "name": dom_name,
            "canceled": True,
            "received_bytes": total_bytes,
            "expected_bytes": expected_bytes,
        }

    elapsed_sec = max(0.001, time.monotonic() - t_start)
    elapsed_ms = max(1, int(round(elapsed_sec * 1000.0)))
    average_mbps = (total_bytes * 8.0) / (elapsed_sec * 1000000.0)
    if window_bytes > 0:
        tail_dt = max(0.001, time.monotonic() - t_win)
        tail_mbps = (window_bytes * 8.0) / (tail_dt * 1000000.0)
        window_samples.append(tail_mbps)
        if tail_mbps > peak_mbps:
            peak_mbps = tail_mbps
    if peak_mbps < average_mbps:
        peak_mbps = average_mbps

    sample_count = max(1, len(window_samples))
    stability = _compute_stability(window_samples)

    # Step 4: report result (failure MUST NOT discard local result or re-download)
    reported = False
    if _notify(95, "%s: reporting result" % dom_name):
        try:
            client.post(
                "%s/speed-test/report" % API_PREFIX,
                body={
                    "session_id": session_id,
                    "report_token": report_token,
                    "average_mbps": round(min(1000000.0, average_mbps), 3),
                    "peak_mbps": round(min(1000000.0, peak_mbps), 3),
                    "elapsed_ms": elapsed_ms,
                    "sample_count": sample_count,
                },
                auth=True,
                retry=False,
                base_url=media_base,
            )
            reported = True
        except Exception as exc:
            i18n.log("Speedtest report failed (keeping local result): %s" % exc)

    return {
        "domain_id": dom_id,
        "name": dom_name,
        "access_domain": line_access,
        "delivery_domain": media_base,
        "latency_ms": latency_ms,
        "average_mbps": round(average_mbps, 2),
        "peak_mbps": round(peak_mbps, 2),
        "stability": round(stability, 3),
        "elapsed_ms": elapsed_ms,
        "sample_count": sample_count,
        "display_location": str(net_info.get("display_location") or ""),
        "isp_name": str(net_info.get("isp_name") or ""),
        "scope": str(net_info.get("scope") or ""),
        "reported": reported,
        "tested_at": int(time.time()),
        "canceled": False,
    }


def _rank_key(result):
    """Higher is better: throughput primary, stability & lower latency tiebreakers."""
    avg = float(result.get("average_mbps") or 0.0)
    stab = float(result.get("stability") or 0.0)
    peak = float(result.get("peak_mbps") or 0.0)
    lat = float(result.get("latency_ms") or 9999.0)
    return (avg * (0.85 + 0.15 * stab), avg, peak, -lat)


def select_best_delivery_domain(client, progress_cb=None, size_mib=None):
    """Speedtest all available domains, persist results, and select the best one."""
    domains = list_access_domains(client)
    if not domains:
        raise DomainError("No playback domains available")

    results = []
    total = len(domains)
    for idx, dom in enumerate(domains):
        def _sub_cb(pct, msg, _i=idx):
            if callable(progress_cb):
                overall = int(((_i + pct / 100.0) / float(total)) * 100)
                return progress_cb(overall, "[%d/%d] %s" % (_i + 1, total, msg))
            return True

        try:
            res = run_domain_speedtest(
                client, dom, size_mib=size_mib, progress_cb=_sub_cb
            )
        except Exception as exc:
            i18n.log("Speedtest failed for %s: %s" % (dom.get("name"), exc))
            res = {
                "domain_id": str(dom["id"]),
                "name": str(dom.get("name") or dom["id"]),
                "access_domain": config.normalize_base_url(dom.get("domain") or ""),
                "error": str(exc),
                "average_mbps": 0.0,
                "peak_mbps": 0.0,
                "stability": 0.0,
                "latency_ms": 9999.0,
                "canceled": False,
            }
        results.append(res)
        if res.get("canceled"):
            break

    successful = [
        r for r in results
        if not r.get("canceled") and not r.get("error") and r.get("average_mbps", 0) > 0
    ]
    successful.sort(key=_rank_key, reverse=True)
    best = successful[0] if successful else None

    cache = state.get_domain_cache()
    speed_map = cache.get("speed_results")
    if not isinstance(speed_map, dict):
        speed_map = {}
    for r in results:
        if not r.get("canceled") and not r.get("error"):
            speed_map[r["domain_id"]] = {
                "average_mbps": r.get("average_mbps", 0.0),
                "peak_mbps": r.get("peak_mbps", 0.0),
                "latency_ms": r.get("latency_ms", 0.0),
                "stability": r.get("stability", 0.0),
                "display_location": r.get("display_location", ""),
                "isp_name": r.get("isp_name", ""),
                "tested_at": r.get("tested_at", int(time.time())),
            }
    cache["speed_results"] = speed_map

    if best is not None:
        cache["selected_domain_id"] = best["domain_id"]
        cache["selected_domain_name"] = best["name"]
        if best.get("access_domain"):
            cache["access_domain"] = best["access_domain"]
            client.access_domain = best["access_domain"]
    cache["updated_at"] = int(time.time())
    state.save_domain_cache(cache)

    return {"best": best, "results": results}


def get_active_delivery_host(client, domain_id=None):
    """Ensure a playback domain is selected and resolve its active Delivery Domain."""
    dom_id = str(domain_id or config.get_delivery_domain_id() or "").strip()
    if not dom_id:
        domains = list_access_domains(client)
        if not domains:
            raise DomainError("No playback domains available")
        first = domains[0]
        _persist_selected_domain(first)
        dom_id = str(first["id"])
        access = config.normalize_base_url(first.get("domain") or "")
        if access:
            client.access_domain = access
    return resolve_delivery_domain(client, dom_id)
