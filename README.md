# GoAT — Governance Operations Analytics Tool

> A production-grade Dash web application for analysing World Bank lending operations across keyword hierarchies, regions, and lending instruments — powered by Azure Databricks and Unity Catalog.

---

## Table of Contents

- [Overview](#overview)
- [Architecture](#architecture)
- [Project Structure](#project-structure)
- [Prerequisites](#prerequisites)
- [Local Setup](#local-setup)
- [Running the App](#running-the-app)
- [Application Tabs](#application-tabs)
- [SQL Query Design](#sql-query-design)
- [Data Source](#data-source)
- [Deployment (Posit Connect)](#deployment-posit-connect)
- [Development Notes](#development-notes)

---

## Overview

GoAT allows users to search and analyse 10,000+ World Bank projects across three operation types — **Development Policy Operations (DPO)**, **Investment Project Financing (IPF)**, and **Program-for-Results (PfoR)** — using configurable keyword hierarchies (e.g. PIM, PAM, DRM, SOE).

Key capabilities:

- Filter projects by **Lending Instrument**, **Region**, and **Keyword Hierarchy**
- Apply keyword filters using **AND** (project must match all) or **OR** (project must match any) logic
- Visualise project trends with stacked bar charts by **Project Status** and **Lending Instrument**
- **Download** filtered project data as CSV
- All queries execute **dynamically** against a Unity Catalog Delta Lake table — no stale local files

This Dash app replaces the previous Streamlit prototype and introduces a proper cloud-based data pipeline with OAuth2 service-principal authentication, in-process TTL caching, and a medallion-architecture-aligned data source.

---

## Architecture

```
Browser
   │
   ▼
Dash App  (app.py)
   │
   ├── Layout & Callbacks        app.py
   ├── Chart Builders            utils.py
   ├── SQL Query Builders        queries.py  ◄─── QueryService (singleton + TTL cache)
   ├── Constants & Config        constants.py
   └── Dark Theme Styles         assets/goat.css
                                      │
                                      ▼
                         Azure Databricks SQL Warehouse
                         (OAuth2 M2M — service principal)
                                      │
                                      ▼
                         Unity Catalog Delta Lake Table
                         prd_mega.saiana95.0a_goat_overall_data
```

**Data flow on "Apply Filters" click:**

1. `app.py` reads filter State values (instruments, regions, keywords, AND/OR)
2. `queries.py` assembles parameterised SQL with a `WHERE` clause built from the active selections
3. `QueryService.execute_query()` checks the in-process TTL cache; on a miss it connects to the SQL warehouse via the Databricks SQL connector
4. Results are returned as a pandas DataFrame, passed to `utils.py` chart builders, and rendered by Dash

---

## Project Structure

```
goat/
├── app.py                  # Dash app: layout, all callbacks, entry point
├── queries.py              # QueryService, SQL builders, Databricks auth
├── utils.py                # Plotly chart builders
├── constants.py            # Table name, column names, colours, layout defaults
├── assets/
│   └── goat.css            # Dark theme overrides, Dropdown pill styling
├── .env.sample             # Template — copy to .env and fill in values
├── requirements.txt        # Python dependencies
└── README.md
```

| File | Responsibility |
|------|---------------|
| `app.py` | Dash layout, 5 callbacks, WSGI `server` export |
| `queries.py` | `QueryService` singleton, TTL cache, all SQL builders |
| `utils.py` | `build_project_status_chart`, `build_lending_instrument_chart`, `build_empty_chart` |
| `constants.py` | Single source of truth for table name, `COL_*` identifiers, chart colours |
| `assets/goat.css` | Dark theme, red multi-value Dropdown pills, scrollbar styling |

---

## Prerequisites

| Requirement | Version |
|-------------|---------|
| Python | ≥ 3.10 |
| Databricks SQL Warehouse | Running (not terminated) |
| Service Principal | `Can Use` permission on the warehouse; `SELECT` on the UC table |
| Unity Catalog table | `prd_mega.saiana95.0a_goat_overall_data` |

---

## Local Setup

```bash
# 1. Clone / download the project
cd GoAT

# 2. Create and activate a virtual environment
python -m venv venv
# Windows
venv\Scripts\activate
# macOS / Linux
source venv/bin/activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Configure environment variables
cp .env.sample .env
#    → open .env and fill in the four required values (see below)

# 5. Add the World Bank logo
#    Place Logo.png in the assets/ folder
#    (any 48×48 px PNG works as a placeholder during development)
```

## Running the App

```bash
python app.py
```

Dash will print:

```
Dash is running on http://0.0.0.0:8050/
```

Open **`http://localhost:8050`** in your browser (`0.0.0.0` is a bind address).

For production use gunicorn:

```bash
gunicorn app:server -b 0.0.0.0:8050 --workers 2 --timeout 120
```

---

## Application Tabs

### Tab 1 — Dashboard

The main analytics view. Divided into a filter sidebar (left) and a content area (right).

**Filters (sidebar)**

| Filter | Behaviour |
|--------|-----------|
| Select Lending Instrument | Multi-select; pre-selects all on load |
| Select Region | Multi-select; **cascades** from Lending Instrument — options update automatically when the instrument selection changes |
| Filter by Keywords | Multi-select of keyword hierarchy names (e.g. PIM, DRM, PAM) |
| Keyword filter logic | **AND** — project must contain all selected hierarchies; **OR** — project must contain any |
| Apply Filters button | Fires all three SQL queries and refreshes metric + charts |

**Content area**

- **Total Number of Projects** — distinct `PROJ_ID` count matching the active filters
- **Project Status** sub-tab — stacked bar chart: projects per approval FY, coloured by status (Active / Closed)
- **Lending Instrument** sub-tab — stacked bar chart: projects per approval FY, coloured by lending instrument type
- **Download Data** sub-tab — paginated, filterable, sortable DataTable with an **Export CSV** button

### Tab 2 — Keywords

Keyword hierarchy management. *(Under development — coming in a future release.)*

### Tab 3 — About

Background on the GoAT initiative, the PIIAG Community of Practice, and data sources.

---

## SQL Query Design

All SQL is assembled dynamically in `queries.py` from three filter dimensions. The `WHERE` clause is built by `_build_where()` and is empty (no filter) when the user has not made a selection — matching the "show all data by default" behaviour.

### Keyword AND / OR logic

Since the underlying table has **one row per project × hierarchy combination**, keyword filtering uses a `PROJ_ID` subquery to avoid inflating counts:

**AND** — project must have all `n` selected hierarchies present:
```sql
SELECT   PROJ_ID
FROM     `prd_mega`.`saiana95`.`0a_goat_overall_data`
WHERE    hierarchy_name     IN ('PIM', 'DRM')
  AND    Ishierarchy_present = 'Yes'
GROUP BY PROJ_ID
HAVING   COUNT(DISTINCT hierarchy_name) = 2
```

**OR** — project must have any selected hierarchy present:
```sql
SELECT DISTINCT PROJ_ID
FROM            `prd_mega`.`saiana95`.`0a_goat_overall_data`
WHERE           hierarchy_name     IN ('PIM', 'DRM')
  AND           Ishierarchy_present = 'Yes'
```

This subquery is then used as `WHERE PROJ_ID IN (...)` in the outer aggregation query, keeping `COUNT(DISTINCT PROJ_ID)` accurate regardless of how many hierarchy rows each project has.

### Query caching

`QueryService` maintains an in-process dictionary keyed by the full SQL string. Entries expire after `QUERY_CACHE_TTL_SECONDS` (default 5 minutes). A `threading.Lock` ensures cache reads and writes are safe across Dash's multi-threaded worker model.

---

## Data Source

| Property | Value |
|----------|-------|
| Catalog | `prd_mega` |
| Schema | `saiana95` |
| Table | `0a_goat_overall_data` |
| Full reference | `` `prd_mega`.`saiana95`.`0a_goat_overall_data` `` |
| Grain | One row per `PROJ_ID × hierarchy_name` |

Key columns used by the app:

| Column | Description |
|--------|-------------|
| `PROJ_ID` | Unique project identifier |
| `PROJ_DISPLAY_NAME` | Full project name |
| `PROJ_APPRVL_FY` | Board approval fiscal year |
| `PROJ_STAT_NAME` | Project status (Active / Closed / …) |
| `LNDNG_INSTR_LONG_NAME` | Lending instrument type |
| `RGN_NAME` | World Bank region |
| `PROJ_DEV_OBJECTIVE_DESC` | Project development objective text |
| `hierarchy_name` | Keyword hierarchy label (e.g. `PIM`, `DRM`) |
| `Ishierarchy_present` | `'Yes'` if the project matches this hierarchy |

---

## Deployment (Posit Connect)

1. Ensure `requirements.txt` is up to date
2. Set the four Databricks environment variables in the Posit Connect content settings → **Vars** tab (do **not** upload `.env`)
3. The app exposes `server = app.server` (the underlying Flask WSGI app) which Posit Connect's gunicorn process picks up automatically
4. Place `Logo.png` in `assets/` before bundling — Dash serves the entire `assets/` folder as static files

---

## Development Notes

- **Adding a new chart**: implement `build_<name>_chart(df)` in `utils.py`, add a `build_<name>_query()` function in `queries.py`, add a corresponding `get_<name>_data()` method to `QueryService`, then wire an `Output` + `dcc.Graph` in `app.py`.
- **Adding a new filter dimension**: add a `_build_where` condition and a new module-level query builder in `queries.py`; the `QueryService` domain methods simply pass it through.
- **Cache invalidation**: call `QueryService.get_instance().clear_cache()` to flush all cached results (e.g. after a data pipeline run).
- **Column renames**: update `constants.py` only — all `COL_*` identifiers propagate automatically to `queries.py`, `utils.py`, and `app.py`.