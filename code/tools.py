"""Data access tools: one function per LLM tool for querying SQLite databases and media files."""

from __future__ import annotations

import base64
import logging
import os
import re
import sqlite3
import threading
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parent.parent
_DATASET = _REPO_ROOT / "dataset"
_BRIEFS_DIR = _DATASET / "campaign_briefs"

# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------

_media_cache: dict[str, str] = {}
_api_usage: list[dict] = []
_usage_lock = threading.Lock()

def get_api_usage() -> list[dict]:
    with _usage_lock:
        return list(_api_usage)

def reset_api_usage() -> None:
    with _usage_lock:
        _api_usage.clear()

# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _db(name: str) -> sqlite3.Connection:
    """Open a SQLite database from dataset/ and return a connection with Row factory."""
    path = _DATASET / name
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    return con


def _rows_to_dicts(rows) -> list[dict]:
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# 2.1  get_campaign_brief
# ---------------------------------------------------------------------------


def get_campaign_brief(campaign_id: str) -> dict:
    """Return the parsed campaign brief for the given campaign_id.

    Scans all .md files in dataset/campaign_briefs/ for a line that contains
    the campaign_id (e.g. "campaign_03"), then parses the structured fields.

    Returns a dict with keys:
        campaign_id, brand, brief_text, primary_metric, qualifying_outcome,
        total_budget_usd, testing_allowance_usd, decision_deadline_days
    """
    matched_text: Optional[str] = None
    brand: Optional[str] = None

    for md_file in sorted(_BRIEFS_DIR.glob("*.md")):
        text = md_file.read_text(encoding="utf-8")
        # Look for the campaign_id in a "Campaign ID" line.
        # Brief format:  - **Campaign ID** `campaign_03`
        if campaign_id in text:
            matched_text = text
            # Extract brand from H1 heading: "# BrandName · subtitle"
            for line in text.splitlines():
                stripped = line.strip()
                if stripped.startswith("# "):
                    heading = stripped[2:].strip()
                    brand = heading.split("·")[0].strip() if "·" in heading else heading
                    break
            break

    if matched_text is None:
        logger.warning("No brief file found for campaign_id=%r", campaign_id)
        return {
            "campaign_id": campaign_id,
            "brand": None,
            "brief_text": None,
            "primary_metric": None,
            "qualifying_outcome": None,
            "total_budget_usd": None,
            "testing_allowance_usd": None,
            "decision_deadline_days": None,
        }

    def _extract_field(label: str) -> Optional[str]:
        """Return text that follows a **Label** marker on the same line."""
        pattern = re.compile(
            r"\*\*" + re.escape(label) + r"\*\*\s+(.*)",
            re.IGNORECASE,
        )
        m = pattern.search(matched_text)
        return m.group(1).strip() if m else None

    def _parse_usd(text: Optional[str]) -> Optional[float]:
        if not text:
            return None
        # Match "USD 580." or "Up to USD 280 of the total."
        m = re.search(r"USD\s+([\d,]+(?:\.\d+)?)", text, re.IGNORECASE)
        if m:
            return float(m.group(1).replace(",", ""))
        # Fallback: bare number
        m = re.search(r"([\d,]+(?:\.\d+)?)", text)
        if m:
            return float(m.group(1).replace(",", ""))
        return None

    total_budget_raw = _extract_field("Total budget")
    testing_allowance_raw = _extract_field("Testing allowance")

    return {
        "campaign_id": campaign_id,
        "brand": brand,
        "brief_text": matched_text,
        "primary_metric": _extract_field("Primary metric"),
        "qualifying_outcome": _extract_field("Qualifying outcome"),
        "total_budget_usd": _parse_usd(total_budget_raw),
        "testing_allowance_usd": _parse_usd(testing_allowance_raw),
        "decision_deadline_days": _extract_field("Decision deadline"),
    }


# ---------------------------------------------------------------------------
# 2.2  get_case_scopes
# ---------------------------------------------------------------------------


def get_case_scopes(case_id: str) -> list[dict]:
    """Return all scope records for case_id from case_scopes.sqlite.

    Each dict has columns: scope_id, case_id, country, region, audience,
    platform, channel, device, os, language, age_band, eligible (int 0/1),
    max_spend_usd (float or None).
    """
    con = _db("case_scopes.sqlite")
    try:
        cur = con.execute(
            "SELECT * FROM case_scopes WHERE case_id = ?", (case_id,)
        )
        rows = _rows_to_dicts(cur.fetchall())
    finally:
        con.close()

    if not rows:
        logger.warning("No scopes found for case_id=%r", case_id)

    return rows


# ---------------------------------------------------------------------------
# 2.3  get_deliveries
# ---------------------------------------------------------------------------


def get_deliveries(scope_ids: list[str], as_of: str) -> list[dict]:
    """Return delivery records for the given scope IDs on or before as_of.

    Args:
        scope_ids: list of scope_id strings, e.g. ["scope_01", "scope_02"]
        as_of:     ISO date string, e.g. "2026-06-01"

    Returns:
        List of dicts with columns: delivery_id, scope_id, delivery_date,
        impressions, clicks, interactions, video_starts, spend_usd, ad_id.
    """
    if not scope_ids:
        return []

    placeholders = ", ".join("?" for _ in scope_ids)
    sql = (
        f"SELECT * FROM delivery_report "
        f"WHERE scope_id IN ({placeholders}) AND delivery_date <= ? "
        f"ORDER BY delivery_date ASC"
    )
    params = list(scope_ids) + [as_of]

    con = _db("delivery_report.sqlite")
    try:
        cur = con.execute(sql, params)
        return _rows_to_dicts(cur.fetchall())
    finally:
        con.close()


# ---------------------------------------------------------------------------
# 2.4  get_outcome_reports
# ---------------------------------------------------------------------------


def get_outcome_reports(delivery_id: str, as_of: str) -> list[dict]:
    """Return outcome report rows for delivery_id reported on or before as_of.

    Args:
        delivery_id: e.g. "delivery_01"
        as_of:       ISO date string

    Returns:
        List of dicts with columns: report_id, delivery_id, event, stage,
        count, reported_on, settles_on (may be None),
        measurement_definition (may be None).
    """
    con = _db("outcome_reports.sqlite")
    try:
        cur = con.execute(
            "SELECT * FROM outcome_reports "
            "WHERE delivery_id = ? AND reported_on <= ?",
            (delivery_id, as_of),
        )
        return _rows_to_dicts(cur.fetchall())
    finally:
        con.close()


# ---------------------------------------------------------------------------
# 2.5  get_secondary_reports
# ---------------------------------------------------------------------------


def get_secondary_reports(delivery_id: str, as_of: str) -> list[dict]:
    """Return secondary metric report rows for delivery_id reported on or before as_of.

    Args:
        delivery_id: e.g. "delivery_01"
        as_of:       ISO date string

    Returns:
        List of dicts with columns: report_id, delivery_id, metric, numerator,
        denominator, window_days, reported_on, settles_on (may be None).
    """
    con = _db("secondary_reports.sqlite")
    try:
        cur = con.execute(
            "SELECT * FROM secondary_reports "
            "WHERE delivery_id = ? AND reported_on <= ?",
            (delivery_id, as_of),
        )
        return _rows_to_dicts(cur.fetchall())
    finally:
        con.close()


# ---------------------------------------------------------------------------
# 2.6  get_ad_details
# ---------------------------------------------------------------------------


def get_ad_details(ad_ids: list[str]) -> list[dict]:
    """Return ad records from ads.sqlite for the given ad_ids.

    Each dict: ad_id, campaign_id, ad_copy, cta, media_path, ad_source, brand.
    """
    if not ad_ids:
        return []
    con = _db("ads.sqlite")
    try:
        placeholders = ", ".join("?" for _ in ad_ids)
        cur = con.execute(
            f"SELECT ad_id, campaign_id, ad_copy, cta, media_path, "
            f"ad_source, brand FROM ads WHERE ad_id IN ({placeholders})",
            tuple(ad_ids),
        )
        return _rows_to_dicts(cur.fetchall())
    finally:
        con.close()


# ---------------------------------------------------------------------------
# 2.7  get_ad_limits
# ---------------------------------------------------------------------------


def get_ad_limits(scope_id: str, ad_id: str, as_of: str) -> Optional[dict]:
    """Return the most recently effective ad-limit record for scope_id / ad_id.

    Filters to effective_on <= as_of and returns the row with the latest
    effective_on.  Returns None if no matching record exists.

    Dict keys: limit_id, scope_id, ad_id, max_spend_usd, remaining_capacity,
    effective_on, reported_on, reason.
    """
    con = _db("ad_limits.sqlite")
    try:
        cur = con.execute(
            "SELECT * FROM ad_limits "
            "WHERE scope_id = ? AND ad_id = ? AND effective_on <= ? AND reported_on <= ? "
            "ORDER BY effective_on DESC LIMIT 1",
            (scope_id, ad_id, as_of, as_of),
        )
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        con.close()


# ---------------------------------------------------------------------------
# 2.8  get_ab_tests
# ---------------------------------------------------------------------------


def get_ab_tests(identifier: str, as_of: str) -> list[dict]:
    """Return A/B test arm records for identifier with reported_on <= as_of.

    identifier may be a comparison_id (e.g. "ab-test_01") or a delivery_id
    (e.g. "delivery_01").  Tries comparison_id first; if no results, retries
    with delivery_id.

    Each dict: comparison_id, arm_id, delivery_id, assignment_method,
    changed_element, held_fixed, reported_on.
    """
    con = _db("ab_tests.sqlite")
    try:
        cur = con.execute(
            "SELECT * FROM ab_tests "
            "WHERE comparison_id = ? AND reported_on <= ?",
            (identifier, as_of),
        )
        rows = _rows_to_dicts(cur.fetchall())
        if rows:
            return rows
        # Retry by delivery_id
        cur = con.execute(
            "SELECT * FROM ab_tests "
            "WHERE delivery_id = ? AND reported_on <= ?",
            (identifier, as_of),
        )
        return _rows_to_dicts(cur.fetchall())
    finally:
        con.close()


# ---------------------------------------------------------------------------
# 2.9  get_video_segments
# ---------------------------------------------------------------------------


def get_video_segments(delivery_id: str, as_of: str) -> list[dict]:
    """Return video segment engagement rows for delivery_id with reported_on <= as_of.

    Rows are ordered by segment_start_ms ASC.

    Each dict: segment_report_id, delivery_id, segment_start_ms,
    segment_end_ms, playbacks_at_start, playbacks_at_end, cta_clicks,
    reported_on.
    """
    con = _db("video_segment_metrics.sqlite")
    try:
        cur = con.execute(
            "SELECT * FROM video_segment_metrics "
            "WHERE delivery_id = ? AND reported_on <= ? "
            "ORDER BY segment_start_ms ASC",
            (delivery_id, as_of),
        )
        return _rows_to_dicts(cur.fetchall())
    finally:
        con.close()


# ---------------------------------------------------------------------------
# 2.10  describe_media
# ---------------------------------------------------------------------------


def describe_media(media_path: str) -> str:
    """Return a textual description of an advertisement image or video.

    media_path is the value from ads.sqlite, e.g. "media/nike/ad.jpg".
    The function resolves it against dataset/.

    - Missing file → logs a warning and returns "".
    - Image (jpg/jpeg/png/gif/webp) → calls the OpenAI vision API (gpt-4o).
    - If the OpenAI API key is not set → returns "[Image: <filename>]".
    - On API error → logs a warning and returns "[Vision API error: <filename>]".
    - Video → returns "[Video: <filename>]".
    - Results are cached in _media_cache keyed on the resolved absolute path.
    """
    paths=[p.strip() for p in media_path.splitlines() if p.strip()]
    if len(paths)>1:
        results=[]
        for index,path in enumerate(paths,1):
            results.append(f"Asset {index} ({Path(path).name}): {describe_media(path)}")
        return '\n'.join(results)
    file_path = (_DATASET / (paths[0] if paths else media_path)).resolve()
    media_root = (_DATASET / 'media').resolve()
    try:
        file_path.relative_to(media_root)
    except ValueError:
        logger.warning('Media path is outside dataset/media: %s', media_path)
        return ''
    abs_path_str = str(file_path)

    if abs_path_str in _media_cache:
        return _media_cache[abs_path_str]

    if not file_path.exists():
        logger.warning("Media file not found: %s", abs_path_str)
        _media_cache[abs_path_str] = ""
        return ""

    suffix = file_path.suffix.lower().lstrip(".")
    image_exts = {"jpg", "jpeg", "png", "gif", "webp"}

    if suffix not in image_exts:
        result = f"[Video: {file_path.name}]"
        _media_cache[abs_path_str] = result
        return result

    # --- Image: call vision API ---
    api_key = os.environ.get("OPENAI_API_KEY", "")
    if not api_key:
        result = f"[Image: {file_path.name}]"
        _media_cache[abs_path_str] = result
        return result

    try:
        import openai  # local import so the module loads without openai installed

        img_bytes = file_path.read_bytes()
        b64 = base64.b64encode(img_bytes).decode("utf-8")

        mime_map = {
            "jpg": "image/jpeg",
            "jpeg": "image/jpeg",
            "png": "image/png",
            "gif": "image/gif",
            "webp": "image/webp",
        }
        mime = mime_map.get(suffix, "image/jpeg")

        client = openai.OpenAI(api_key=api_key)
        response = client.chat.completions.create(
            model="gpt-4o",
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{mime};base64,{b64}"},
                        },
                        {
                            "type": "text",
                            "text": (
                                "Describe this advertisement image in detail. "
                                "Include: the product shown, any visible text or "
                                "headlines, the call to action, visual style, "
                                "colors, and any notable creative elements."
                            ),
                        },
                    ],
                }
            ],
            max_tokens=512,
        )
        result = response.choices[0].message.content or ""
        if response.usage:
            with _usage_lock:
                _api_usage.append({'provider':'openai','model':'gpt-4o','calls':1,
                    'input_tokens':response.usage.prompt_tokens or 0,
                    'output_tokens':response.usage.completion_tokens or 0})
    except Exception as exc:
        logger.warning("Vision API error for %s: %s", abs_path_str, exc)
        result = f"[Vision API error: {file_path.name}]"

    _media_cache[abs_path_str] = result
    return result


# ---------------------------------------------------------------------------
# 2.11  get_delivery_by_id
# ---------------------------------------------------------------------------


def get_delivery_by_id(delivery_id: str, as_of: str) -> Optional[dict]:
    """Return a delivery record with its outcome and secondary reports.

    Returns a dict::

        {
            "delivery":  <delivery_report row dict>,
            "outcomes":  [<outcome_report dicts filtered to reported_on <= as_of>],
            "secondary": [<secondary_report dicts filtered to reported_on <= as_of>],
        }

    Returns None if no delivery row matches delivery_id.
    """
    con = _db("delivery_report.sqlite")
    try:
        cur = con.execute(
            "SELECT * FROM delivery_report WHERE delivery_id = ? AND delivery_date <= ?",
            (delivery_id, as_of),
        )
        row = cur.fetchone()
    finally:
        con.close()

    if row is None:
        return None

    delivery = dict(row)
    outcomes = get_outcome_reports(delivery_id, as_of)
    secondary = get_secondary_reports(delivery_id, as_of)

    return {
        "delivery": delivery,
        "outcomes": outcomes,
        "secondary": secondary,
    }
