# Multi-AI Web Dataset Builder

An intelligent full-stack web extraction and structured dataset synthesis platform built with **Python (Flask)**, **BeautifulSoup4**, **Authlib (Google OAuth 2.0)**, and a **Multi-Model Cloud AI + Semantic NLP** pipeline.

Users provide target website URLs and custom column schemas, and the system automatically scrapes, cleans, synthesizes structured records across specialized language models, and exports formatted **CSV**, **Excel (`.xlsx`)**, and **JSON** datasets.

---

## Key Features

* **Multi-AI Synthesis Pool with Automatic Failover:** Rotates requests across four specialized models (`GPT-OSS 120B`, `Llama 3.3 70B`, `GPT-OSS 20B`, and `Llama 4 Scout`) with token-budget trimming and rate-limit backoff, falling back gracefully to a built-in **Semantic NLP Engine** when offline or rate-limited.
* **Domain-Agnostic Extraction:** Tested across healthcare & referral hospitals, commercial banking tariffs, renewable energy utilities, e-commerce catalogs, and academic portals.
* **Optional Auto-NLP Enrichment:** Automatically appends `domain_category`, `sentiment`, and `key_entities` columns on demand.
* **Strict Authentication & Data Isolation:** Supports **Google OAuth 2.0 / OpenID Connect** (`Continue with Google`) and validated email/password accounts with 30-day session persistence and per-user SQLite workspace isolation.
* **Compact High-Density Preview & Multi-Format Export:** Displays synthesized records in a zero-waste table with collapsible multi-item lists (`+ N more`) and exports to:
  * **CSV (`.csv`)** — UTF-8 BOM encoded with pipe-delimited multi-value cells.
  * **Excel (`.xlsx`)** — Two-sheet workbook (`Extracted Dataset` + `Metadata & Audit`) with auto-fitted column widths, wrapped row heights, frozen headers, and auto-filters.
  * **JSON (`.json`)** — Indented schema containing dataset metadata and structured records.

---

## Technology Stack

* **Backend:** Python 3.10+, Flask, Flask-Login, Flask-SQLAlchemy, Authlib
* **Scraping & AI Synthesis:** Requests, BeautifulSoup4, Multi-Model Groq Cloud API Pool, Local Semantic NLP Engine
* **Data & Export Processing:** Pandas, OpenPyXL
* **Database:** SQLite (`dataset_builder.db` with automatic schema migration)
* **Frontend:** HTML5, CSS3 (Dark Olive & Mint Workspace UI)

---

## Quick Start Setup

1. **Clone the repository:**
   ```bash
   git clone [https://github.com/Sammy-117q/](https://github.com/Sammy-117q/)<your-repo-name>.git
   cd <your-repo-name>