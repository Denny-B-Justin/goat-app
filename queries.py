"""
GoAT — Databricks SQL query service.

Design mirrors the PIA facility-coverage-optimizer pattern:
  • OAuth2 service-principal credentials (no PAT)
  • In-memory TTL cache, thread-safe via a lock
  • All SQL assembled from filter parameters — never hand-edited strings in app.py

All public methods return plain pandas DataFrames; callers never import `sql`.
"""

import os
import time
import logging
import threading
import pandas as pd
from databricks import sql
from databricks.sdk.core import Config, oauth_service_principal
from typing import Dict, List, Optional, Tuple

try:
    from dotenv import load_dotenv
    load_dotenv()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    logging.info("Loaded environment from .env file")
except ImportError:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    logging.warning("python-dotenv not installed — reading env vars from system only")

from constants import (
    GOAT_TABLE,
    QUERY_CACHE_TTL_SECONDS,
    QUERY_CACHE_MAX_ENTRIES,
    COL_PROJ_ID,
    COL_APPRVL_FY,
    COL_PROJ_STAT,
    COL_LEND_INSTR,
    COL_REGION,
    COL_HIERARCHY,
    COL_IS_HIER,
    COL_IS_HIER_YES,
    DOWNLOAD_COLUMNS,
)

# ── Environment variable validation ───────────────────────────────────────────
SERVER_HOSTNAME = os.getenv("DATABRICKS_SERVER_HOSTNAME")

_REQUIRED: Dict[str, Optional[str]] = {
    "DATABRICKS_SERVER_HOSTNAME": SERVER_HOSTNAME,
    "DATABRICKS_HTTP_PATH":       os.getenv("DATABRICKS_HTTP_PATH"),
    "DATABRICKS_CLIENT_ID":       os.getenv("DATABRICKS_CLIENT_ID"),
    "DATABRICKS_CLIENT_SECRET":   os.getenv("DATABRICKS_CLIENT_SECRET"),
}
_missing = [k for k, v in _REQUIRED.items() if not v]
if _missing:
    raise EnvironmentError(
        "\n\nMissing required environment variables:\n"
        + "\n".join(f"  {k}" for k in _missing)
        + "\n\nCreate a .env file in the project root.  See .env.sample for reference.\n"
    )


# ── OAuth2 credentials provider ────────────────────────────────────────────────

def credentials_provider():
    """Return OAuth2 service-principal credentials for the Databricks SQL connector."""
    config = Config(
        host          = f"https://{SERVER_HOSTNAME}",
        client_id     = os.getenv("DATABRICKS_CLIENT_ID"),
        client_secret = os.getenv("DATABRICKS_CLIENT_SECRET"),
    )
    return oauth_service_principal(config)


# ═══════════════════════════════════════════════════════════════════════════════
# SQL builder helpers
# ═══════════════════════════════════════════════════════════════════════════════

def _quote_list(values: List[str]) -> str:
    """
    Produce a SQL IN-list literal: ('val1', 'val2', ...).
    Internal single-quotes are doubled to prevent injection.
    """
    escaped = ", ".join(f"'{v.replace(chr(39), chr(39) * 2)}'" for v in values)
    return f"({escaped})"


def _hierarchy_subquery(hierarchies: List[str], and_or: str) -> str:
    """
    Return a correlated subquery selecting PROJ_IDs that satisfy the
    keyword / hierarchy filter.

    AND  (n > 1) → project must contain ALL listed hierarchies
                   (HAVING COUNT(DISTINCT hierarchy_name) = n)
    OR            → project must contain ANY listed hierarchy
                   (DISTINCT PROJ_ID IN selected set)
    """
    hier_sql = _quote_list(hierarchies)
    n        = len(hierarchies)

    if and_or == "AND" and n > 1:
        return (
            f"(\n"
            f"    SELECT   {COL_PROJ_ID}\n"
            f"    FROM     {GOAT_TABLE}\n"
            f"    WHERE    {COL_HIERARCHY}     IN {hier_sql}\n"
            f"      AND    {COL_IS_HIER} = '{COL_IS_HIER_YES}'\n"
            f"    GROUP BY {COL_PROJ_ID}\n"
            f"    HAVING   COUNT(DISTINCT {COL_HIERARCHY}) = {n}\n"
            f")"
        )

    # OR — or single-hierarchy AND (semantically identical)
    return (
        f"(\n"
        f"    SELECT DISTINCT {COL_PROJ_ID}\n"
        f"    FROM            {GOAT_TABLE}\n"
        f"    WHERE           {COL_HIERARCHY}     IN {hier_sql}\n"
        f"      AND           {COL_IS_HIER} = '{COL_IS_HIER_YES}'\n"
        f")"
    )


def _build_where(
    instruments: Optional[List[str]],
    regions:     Optional[List[str]],
    hierarchies: Optional[List[str]],
    and_or:      str,
) -> str:
    """
    Assemble a WHERE clause from the three filter dimensions.
    Returns an empty string when no filters are active (unfiltered query).
    """
    conditions: List[str] = []

    if instruments:
        conditions.append(f"{COL_LEND_INSTR} IN {_quote_list(instruments)}")

    if regions:
        conditions.append(f"{COL_REGION} IN {_quote_list(regions)}")

    if hierarchies:
        conditions.append(
            f"{COL_PROJ_ID} IN {_hierarchy_subquery(hierarchies, and_or)}"
        )

    if not conditions:
        return ""
    return "WHERE\n    " + "\n    AND ".join(conditions)


# ═══════════════════════════════════════════════════════════════════════════════
# Named query builders
# (module-level — importable for unit tests or notebook inspection)
# ═══════════════════════════════════════════════════════════════════════════════

def build_project_status_query(
    instruments: Optional[List[str]] = None,
    regions:     Optional[List[str]] = None,
    hierarchies: Optional[List[str]] = None,
    and_or:      str                 = "AND",
) -> str:
    """
    Stacked-bar data: distinct project count grouped by approval FY and
    project status.  Hierarchy filter applied via PROJ_ID subquery so that
    COUNT(DISTINCT PROJ_ID) remains accurate even when the underlying table
    has one row per project × hierarchy combination.

    Sample output for DRM hierarchy, all regions:
        SELECT
            PROJ_APPRVL_FY          AS approval_fy,
            PROJ_STAT_NAME          AS project_status,
            COUNT(DISTINCT PROJ_ID) AS project_count
        FROM `prd_mega`.`sgpbpi163`.`0b_overall_goat_df`
        WHERE
            PROJ_ID IN (
                SELECT DISTINCT PROJ_ID
                FROM   `prd_mega`.`sgpbpi163`.`0b_overall_goat_df`
                WHERE  hierarchy_name = 'DRM'
                  AND  Ishierarchy_present = 'Yes'
            )
        GROUP BY PROJ_APPRVL_FY, PROJ_STAT_NAME
        ORDER BY PROJ_APPRVL_FY ASC
    """
    where = _build_where(instruments, regions, hierarchies, and_or)
    return (
        f"SELECT\n"
        f"    {COL_APPRVL_FY}                AS approval_fy,\n"
        f"    {COL_PROJ_STAT}                AS project_status,\n"
        f"    COUNT(DISTINCT {COL_PROJ_ID})  AS project_count\n"
        f"FROM {GOAT_TABLE}\n"
        f"{where}\n"
        f"GROUP BY {COL_APPRVL_FY}, {COL_PROJ_STAT}\n"
        f"ORDER BY {COL_APPRVL_FY} ASC"
    )


def build_lending_instrument_query(
    instruments: Optional[List[str]] = None,
    regions:     Optional[List[str]] = None,
    hierarchies: Optional[List[str]] = None,
    and_or:      str                 = "AND",
) -> str:
    """
    Stacked-bar data: distinct project count grouped by approval FY and
    lending instrument.

    Sample output for PIM hierarchy, all instruments, all regions:
        SELECT
            PROJ_APPRVL_FY                   AS approval_fy,
            LNDNG_INSTR_LONG_NAME            AS lending_instrument,
            COUNT(DISTINCT PROJ_ID)           AS project_count
        FROM `prd_mega`.`sgpbpi163`.`0b_overall_goat_df`
        WHERE
            PROJ_ID IN (
                SELECT DISTINCT PROJ_ID ...
            )
        GROUP BY PROJ_APPRVL_FY, LNDNG_INSTR_LONG_NAME
        ORDER BY PROJ_APPRVL_FY ASC
    """
    where = _build_where(instruments, regions, hierarchies, and_or)
    return (
        f"SELECT\n"
        f"    {COL_APPRVL_FY}                AS approval_fy,\n"
        f"    {COL_LEND_INSTR}               AS lending_instrument,\n"
        f"    COUNT(DISTINCT {COL_PROJ_ID})  AS project_count\n"
        f"FROM {GOAT_TABLE}\n"
        f"{where}\n"
        f"GROUP BY {COL_APPRVL_FY}, {COL_LEND_INSTR}\n"
        f"ORDER BY {COL_APPRVL_FY} ASC"
    )


def build_total_count_query(
    instruments: Optional[List[str]] = None,
    regions:     Optional[List[str]] = None,
    hierarchies: Optional[List[str]] = None,
    and_or:      str                 = "AND",
) -> str:
    """Scalar: total distinct project count matching the active filters."""
    where = _build_where(instruments, regions, hierarchies, and_or)
    return (
        f"SELECT COUNT(DISTINCT {COL_PROJ_ID}) AS total_projects\n"
        f"FROM {GOAT_TABLE}\n"
        f"{where}"
    )


def build_download_query(
    instruments: Optional[List[str]] = None,
    regions:     Optional[List[str]] = None,
    hierarchies: Optional[List[str]] = None,
    and_or:      str                 = "AND",
) -> str:
    """
    Project-level DISTINCT rows for the Download Data tab / CSV export.
    Returns one row per unique PROJ_ID with key descriptive columns.
    """
    cols  = ",\n    ".join(DOWNLOAD_COLUMNS)
    where = _build_where(instruments, regions, hierarchies, and_or)
    return (
        f"SELECT DISTINCT\n"
        f"    {cols}\n"
        f"FROM {GOAT_TABLE}\n"
        f"{where}\n"
        f"ORDER BY {COL_APPRVL_FY} DESC, {COL_PROJ_ID} ASC"
    )


def build_regions_query(instruments: Optional[List[str]] = None) -> str:
    """
    Distinct region values, optionally scoped to the selected lending instruments.
    Used for the cascaded Region dropdown.
    """
    base = (
        f"SELECT DISTINCT {COL_REGION}\n"
        f"FROM {GOAT_TABLE}\n"
        f"WHERE {COL_REGION} IS NOT NULL\n"
    )
    if instruments:
        base += f"  AND {COL_LEND_INSTR} IN {_quote_list(instruments)}\n"
    return base + f"ORDER BY {COL_REGION} ASC"


# ── Static option queries (not filter-dependent) ───────────────────────────────

QUERY_LENDING_INSTRUMENTS = (
    f"SELECT DISTINCT {COL_LEND_INSTR}\n"
    f"FROM {GOAT_TABLE}\n"
    f"WHERE {COL_LEND_INSTR} IS NOT NULL\n"
    f"ORDER BY {COL_LEND_INSTR} ASC"
)

QUERY_HIERARCHIES = (
    f"SELECT DISTINCT {COL_HIERARCHY}\n"
    f"FROM {GOAT_TABLE}\n"
    f"WHERE {COL_HIERARCHY} IS NOT NULL\n"
    f"ORDER BY {COL_HIERARCHY} ASC"
)


# ═══════════════════════════════════════════════════════════════════════════════
# QueryService — singleton data-access object
# ═══════════════════════════════════════════════════════════════════════════════

class QueryService:
    """
    Singleton Databricks SQL data-access object with in-memory TTL cache.

    Thread-safe: a threading.Lock guards all cache reads and writes so that
    multiple Dash worker threads share a single cache safely.

    Usage:
        qs = QueryService.get_instance()
        df = qs.get_project_status_data(instruments, regions, hierarchies, and_or)
    """

    _instance: Optional["QueryService"] = None

    @staticmethod
    def get_instance() -> "QueryService":
        """Return the process-wide singleton, creating it on first call."""
        if QueryService._instance is None:
            QueryService._instance = QueryService()
        return QueryService._instance

    def __init__(self) -> None:
        # {sql_string: (expires_at_epoch, dataframe)}
        self._cache: Dict[str, Tuple[float, pd.DataFrame]] = {}
        self._lock  = threading.Lock()

    # ── Cache helpers ──────────────────────────────────────────────────────────

    def _cache_get(self, key: str) -> Optional[pd.DataFrame]:
        with self._lock:
            entry = self._cache.get(key)
            if not entry:
                return None
            expires_at, df = entry
            if time.time() >= expires_at:
                del self._cache[key]
                return None
            return df

    def _cache_set(self, key: str, df: pd.DataFrame) -> None:
        expires_at = time.time() + QUERY_CACHE_TTL_SECONDS
        with self._lock:
            if len(self._cache) >= QUERY_CACHE_MAX_ENTRIES:
                # Evict the oldest entry (insertion-order guaranteed in Python 3.7+)
                oldest = next(iter(self._cache))
                del self._cache[oldest]
            self._cache[key] = (expires_at, df)

    def clear_cache(self) -> None:
        """Flush the entire query cache (useful after data updates)."""
        with self._lock:
            self._cache.clear()
        logging.info("[GoAT] Query cache cleared")

    def invalidate_query(self, query: str) -> None:
        """Remove a single query's cached result."""
        with self._lock:
            removed = self._cache.pop(query, None) is not None
        if removed:
            logging.info("[GoAT] Cache invalidated for: %.80s…", query)

    # ── Core executor ──────────────────────────────────────────────────────────

    def execute_query(self, query: str) -> pd.DataFrame:
        """
        Execute a SQL query against Databricks and return a pandas DataFrame.
        Results are cached by query string for QUERY_CACHE_TTL_SECONDS seconds.
        """
        cached = self._cache_get(query)
        if cached is not None:
            logging.info("[GoAT] CACHE HIT (TTL=%ss): %.60s…", QUERY_CACHE_TTL_SECONDS, query)
            return cached.copy(deep=True)

        t0 = time.time()
        with sql.connect(
            server_hostname      = SERVER_HOSTNAME,
            http_path            = os.getenv("DATABRICKS_HTTP_PATH"),
            credentials_provider = credentials_provider,
        ) as conn:
            cursor = conn.cursor()
            cursor.execute(query)
            rows    = cursor.fetchall()
            columns = [desc[0] for desc in cursor.description]
            df      = pd.DataFrame(rows, columns=columns)

        elapsed = time.time() - t0
        logging.info("[GoAT] DB MISS — %.2fs: %.60s…", elapsed, query)
        self._cache_set(query, df)
        return df.copy(deep=True)

    # ── Domain methods ─────────────────────────────────────────────────────────

    def get_filter_options(self) -> Tuple[List[str], List[str]]:
        """
        Fetch distinct lending instruments and hierarchy names for filter dropdowns.
        Returns: (instruments_sorted, hierarchies_sorted)
        """
        instr_df = self.execute_query(QUERY_LENDING_INSTRUMENTS)
        hier_df  = self.execute_query(QUERY_HIERARCHIES)
        instruments = instr_df[COL_LEND_INSTR].dropna().tolist()
        hierarchies = hier_df[COL_HIERARCHY].dropna().tolist()
        return instruments, hierarchies

    def get_region_options(
        self,
        instruments: Optional[List[str]] = None,
    ) -> List[str]:
        """
        Distinct region names, optionally scoped to selected lending instruments.
        Drives the cascaded Region filter dropdown.
        """
        query = build_regions_query(instruments or [])
        df    = self.execute_query(query)
        return df[COL_REGION].dropna().tolist()

    def get_project_status_data(
        self,
        instruments: Optional[List[str]] = None,
        regions:     Optional[List[str]] = None,
        hierarchies: Optional[List[str]] = None,
        and_or:      str                 = "AND",
    ) -> pd.DataFrame:
        """
        Return aggregated data for the Project Status stacked-bar chart.
        Columns: approval_fy, project_status, project_count
        """
        query = build_project_status_query(instruments, regions, hierarchies, and_or)
        logging.info("[GoAT] Project-status query:\n%s", query)
        return self.execute_query(query)

    def get_lending_instrument_data(
        self,
        instruments: Optional[List[str]] = None,
        regions:     Optional[List[str]] = None,
        hierarchies: Optional[List[str]] = None,
        and_or:      str                 = "AND",
    ) -> pd.DataFrame:
        """
        Return aggregated data for the Lending Instrument stacked-bar chart.
        Columns: approval_fy, lending_instrument, project_count
        """
        query = build_lending_instrument_query(instruments, regions, hierarchies, and_or)
        logging.info("[GoAT] Lending-instrument query:\n%s", query)
        return self.execute_query(query)

    def get_total_count(
        self,
        instruments: Optional[List[str]] = None,
        regions:     Optional[List[str]] = None,
        hierarchies: Optional[List[str]] = None,
        and_or:      str                 = "AND",
    ) -> int:
        """Return the total number of distinct projects matching the active filters."""
        query = build_total_count_query(instruments, regions, hierarchies, and_or)
        df    = self.execute_query(query)
        if df.empty:
            return 0
        return int(df["total_projects"].iloc[0])

    def get_download_data(
        self,
        instruments: Optional[List[str]] = None,
        regions:     Optional[List[str]] = None,
        hierarchies: Optional[List[str]] = None,
        and_or:      str                 = "AND",
    ) -> pd.DataFrame:
        """
        Return project-level DISTINCT rows for the Download Data tab / CSV export.
        Columns match DOWNLOAD_COLUMNS in constants.py.
        """
        query = build_download_query(instruments, regions, hierarchies, and_or)
        logging.info("[GoAT] Download query:\n%s", query)
        return self.execute_query(query)