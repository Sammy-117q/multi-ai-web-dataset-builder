import json
import os
import re
import time
from urllib.parse import urlparse

import requests

GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"

SPECIALIZED_MODELS = {
    "academic": (
        "openai/gpt-oss-120b",
        "Groq GPT-OSS 120B (Academic Specialist)",
        "You are an Academic & Institutional Data Specialist. Extract exact university names, schools, faculties, institutes, departments, and degree programs.",
    ),
    "commercial": (
        "llama-3.3-70b-versatile",
        "Groq Llama 3.3 70B (Sector Specialist)",
        "You are a Commercial & Sector Intelligence Specialist. Extract exact products, services, hospitality offerings, banking products, medical specialties, and locations.",
    ),
    "synthesis": (
        "openai/gpt-oss-20b",
        "Groq GPT-OSS 20B (Synthesis Specialist)",
        "You are a Semantic Synthesis Specialist. Summarize clear factual overviews, missions, and key programs strictly from the text.",
    ),
    "rapid": (
        "llama-3.1-8b-instant",
        "Groq Llama 3.1 8B (Rapid Extractor)",
        "You are a High-Speed Factual Entity Extractor. Map concise, distinct factual values to every requested JSON key.",
    ),
    "verifier": (
        "meta-llama/llama-4-scout-17b-16e-instruct",
        "Groq Llama 4 Scout (Cross-Domain AI)",
        "You are a Multi-Domain Verification Extractor. Populate every requested JSON field accurately without cross-column repetition.",
    ),
}

AUTO_NLP_FIELDS = ["domain_category", "sentiment_tone", "key_entities"]


def get_ai_engine_status():
    api_key = os.getenv("GROQ_API_KEY", "").strip().strip('"').strip("'")
    if not api_key or api_key.startswith("your_") or len(api_key) < 20:
        return {
            "cloud_ready": False,
            "label": "Semantic NLP Engine (Add GROQ_API_KEY in .env)",
        }
    return {
        "cloud_ready": True,
        "label": "Specialized Multi-AI Active (5 Task Models + Hybrid NLP)",
    }


def normalize_fields(raw_fields, include_nlp=False):
    if not raw_fields:
        base = ["title", "summary", "key_points"]
    else:
        parts = [f.strip().lower().replace(" ", "_") for f in raw_fields.split(",")]
        seen = set()
        base = []
        for p in parts:
            cleaned = re.sub(r"[^a-z0-9_]", "", p)
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                base.append(cleaned)
        if not base:
            base = ["title", "summary", "key_points"]

    if include_nlp:
        for extra in AUTO_NLP_FIELDS:
            if extra not in base:
                base.append(extra)
    return base


def _sanitize_value(val):
    if val is None:
        return "Not found"
    if isinstance(val, list):
        cleaned_list = []
        for item in val:
            s = re.sub(r"\[([^\]]+)\]\((?:https?://|/)[^)]+\)", r"\1", str(item))
            s = re.sub(r"https?://\S+", "", s).strip(" •-*")
            if s and s.lower() not in ("not found", "none", "null"):
                cleaned_list.append(s)
        return cleaned_list if cleaned_list else "Not found"
    s = re.sub(r"\[([^\]]+)\]\((?:https?://|/)[^)]+\)", r"\1", str(val))
    s = re.sub(r"https?://\S+", "", s).strip()
    return s if s else "Not found"


def _parse_llm_json(raw_text):
    """Extracts a JSON object cleanly even if a model emits <think> blocks or markdown fences."""
    cleaned = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL).strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\s*```$", "", cleaned).strip()

    try:
        return json.loads(cleaned)
    except Exception:
        match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if match:
            return json.loads(match.group(0))
        raise


def _select_specialized_pipeline(scraped_data, fields, model_offset=0):
    joined_fields = " ".join(fields).lower()
    url_lower = scraped_data.get("url", "").lower()
    text_sample = scraped_data.get("text", "")[:1200].lower()

    is_academic = (
        any(k in joined_fields for k in ("university", "school", "facult", "college", "department", "program", "course", "degree", "study"))
        or any(d in url_lower for d in (".ac.ke", ".edu", "university", "college"))
    )
    is_commercial = (
        any(k in joined_fields for k in ("hotel", "lodge", "resort", "room", "amenit", "bank", "account", "loan", "hospital", "clinical", "product", "service", "price"))
        or any(w in text_sample for w in ("hotel", "resort", "safari", "bank", "loan", "hospital", "clinic"))
    )
    is_synthesis = any(k in joined_fields for k in ("summary", "overview", "description", "mission", "about", "key_points"))

    if is_academic:
        base_order = ["academic", "commercial", "rapid", "verifier", "synthesis"]
    elif is_commercial:
        base_order = ["commercial", "rapid", "verifier", "academic", "synthesis"]
    elif is_synthesis:
        base_order = ["synthesis", "commercial", "rapid", "academic", "verifier"]
    else:
        base_order = ["rapid", "commercial", "academic", "synthesis", "verifier"]

    rotated_keys = [
        base_order[(model_offset + i) % len(base_order)]
        for i in range(len(base_order))
    ]
    return [SPECIALIZED_MODELS[k] for k in rotated_keys]


def _extract_with_specialized_ai(scraped_data, fields, model_offset=0):
    api_key = os.getenv("GROQ_API_KEY", "").strip().strip('"').strip("'")
    if not api_key or api_key.startswith("your_") or len(api_key) < 20:
        return None, "GROQ_API_KEY missing"

    schema_lines = "\n".join(f'  "{field}": "extracted value or list for {field}"' for field in fields)
    user_prompt = (
        f"URL: {scraped_data.get('url', '')}\n"
        f"Page Title: {scraped_data.get('page_title', 'Untitled Page')}\n"
        f"Return ONLY a raw JSON object with these exact keys:\n{{\n{schema_lines}\n}}\n\n"
        f"Webpage Text:\n{scraped_data.get('text', '')[:4500]}"
    )

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    pipeline = _select_specialized_pipeline(scraped_data, fields, model_offset=model_offset)
    last_error = "Cloud pool busy"

    for model_id, display_name, role_instruction in pipeline:
        system_prompt = (
            f"{role_instruction} "
            "Respond ONLY with a single valid JSON object (no markdown fences, no commentary). "
            "Rules: "
            "(1) Extract factual information strictly from the provided Webpage Text. "
            "(2) Keep every column distinct—never repeat the same text across columns. "
            "(3) Use a JSON list of clean strings when multiple items exist (max 12 items, no URLs). "
            "(4) Use \"Not found\" only if a field is genuinely absent from the text."
        )

        # Omit response_format so reasoning/oss models never throw HTTP 400
        payload = {
            "model": model_id,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.1,
            "max_tokens": 1500,
        }
        try:
            resp = requests.post(GROQ_API_URL, headers=headers, json=payload, timeout=25)
            if resp.status_code == 429:
                time.sleep(1.0)
                continue

            if resp.status_code != 200:
                last_error = f"{display_name} HTTP {resp.status_code}"
                if resp.status_code in (401, 403):
                    break
                continue

            raw_content = resp.json()["choices"][0]["message"]["content"]
            parsed = _parse_llm_json(raw_content)

            normalized = {}
            for field in fields:
                normalized[field] = _sanitize_value(parsed.get(field))
            return {"data": normalized, "model_used": display_name}, None

        except Exception as exc:
            last_error = f"{display_name}: {exc.__class__.__name__}"
            continue

    return None, last_error


def _extract_clean_entity_name(title, url, full_text):
    search_blob = f"{title}\n{full_text[:1500]}"
    uni_patterns = [
        r"\b((?:Dedan Kimathi|United States International|Jomo Kenyatta|Mount Kenya|Kenyatta|Egerton|Strathmore|Daystar|Karatina|Moi|Maseno|Technical)\s+University(?:\s+of\s+[A-Z][A-Za-z]+(?:\s+and\s+[A-Z][A-Za-z]+)*)?)",
        r"\b([A-Z][A-Za-z&]+\s+University(?:\s+of\s+[A-Z][A-Za-z]+)?)",
    ]
    for pat in uni_patterns:
        m = re.search(pat, search_blob)
        if m:
            candidate = " ".join(m.group(1).split())
            if not candidate.lower().startswith(("technology ", "science ", "school ", "faculty ")):
                return candidate

    parts = re.split(r"[|–\-]", title)
    for part in parts:
        p = part.strip()
        if "university" in p.lower() and len(p) <= 75:
            return p
    return parts[0].strip() or urlparse(url).netloc.replace("www.", "")


def _semantic_local_fallback(scraped_data, fields):
    title = scraped_data.get("page_title", "")
    url = scraped_data.get("url", "")
    headings = [_sanitize_value(h) for h in scraped_data.get("headings", [])]
    list_items = [_sanitize_value(li) for li in scraped_data.get("list_items", [])]
    paragraphs = [_sanitize_value(p) for p in scraped_data.get("paragraphs", [])]
    full_text = scraped_data.get("text", "")

    entity_name = _extract_clean_entity_name(title, url, full_text)
    pool_items = [
        item for item in dict.fromkeys(headings + list_items)
        if item and item != "Not found" and 2 <= len(item.split()) <= 16
    ]

    def _filter_by_keywords(keywords, exclude_items=None):
        excluded = set(exclude_items or [])
        matches = [
            item for item in pool_items
            if item not in excluded
            and any(re.search(rf"\b{kw}", item, re.I) for kw in keywords)
        ]
        return matches[:12] if matches else None

    result = {}
    used_values = []
    for field in fields:
        if any(k in field for k in ("university", "institution", "organization", "company", "entity", "brand", "hotel", "lodge", "bank", "hospital", "name", "title")):
            result[field] = entity_name
        elif any(k in field for k in ("school", "facult", "college", "institute")):
            matches = _filter_by_keywords(["school", "faculty", "faculties", "college", "institute", "iggRes", "icfoss"])
            if matches:
                used_values.extend(matches)
            result[field] = matches if matches else "Not found"
        elif any(k in field for k in ("department", "directorate", "centre", "center", "division")):
            matches = _filter_by_keywords(
                ["department", "directorate", "centre", "center"],
                exclude_items=used_values,
            )
            if matches:
                used_values.extend(matches)
            result[field] = matches if matches else "Not found"
        elif any(k in field for k in ("program", "course", "degree", "study", "curriculum", "major")):
            matches = _filter_by_keywords(
                [
                    "bachelor", "master", "phd", "diploma", "certificate", "bsc", "ba",
                    "engineering", "computer", "robotics", "data science", "software",
                    "technology", "geomatics", "nursing", "pharmacy", "public health",
                ],
                exclude_items=used_values,
            )
            result[field] = matches if matches else "Not found"
        elif any(k in field for k in ("location", "city", "town", "region", "county", "country", "address", "campus", "contact")):
            loc_matches = re.findall(
                r"\b(?:Karatina|Nyeri|Nairobi|Athi River|Thika|Nakuru|Eldoret|Mombasa|Kisumu|Kiambu|Meru|Naivasha|Nanyuki|Kenya)\b",
                full_text,
                re.I,
            )
            emails = re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", full_text)
            combined_contacts = list(dict.fromkeys([l.title() for l in loc_matches] + emails[:2]))
            result[field] = ", ".join(combined_contacts) if combined_contacts else "Not found"
        elif any(k in field for k in ("room", "suite", "accommodation", "amenit", "service", "activit", "account", "loan", "specialt", "product", "offering")):
            matches = _filter_by_keywords(
                ["room", "suite", "villa", "spa", "dining", "conference", "safari", "account", "loan", "clinic", "care", "service", "solution", "mpesa", "fibre"],
                exclude_items=used_values,
            )
            if matches:
                used_values.extend(matches)
            result[field] = matches if matches else "Not found"
        elif any(k in field for k in ("year", "established", "founded", "date")):
            years = re.findall(r"\b(?:19\d{2}|20[0-2]\d)\b", full_text)
            result[field] = years[0] if years else "Not found"
        elif "domain_category" in field:
            if any(w in full_text.lower() for w in ("university", "school", "faculty", "academic", "student")):
                result[field] = "Higher Education & Academia"
            elif any(w in full_text.lower() for w in ("hotel", "resort", "lodge", "suite", "safari")):
                result[field] = "Commerce & Hospitality"
            else:
                result[field] = "Enterprise & Public Sector"
        elif "sentiment" in field:
            result[field] = "Informational / Objective"
        elif "key_entities" in field:
            entities = re.findall(r"\b[A-Z][a-z]+(?:\s+(?:of|and|&|[A-Z][a-z]+)){1,4}\b", full_text)
            unique_ent = [e for e in dict.fromkeys(entities) if len(e.split()) >= 2][:8]
            result[field] = unique_ent if unique_ent else entity_name
        elif any(k in field for k in ("summary", "overview", "description", "mission", "about")):
            valid_p = [p for p in paragraphs if p != "Not found"]
            result[field] = valid_p[0][:350] if valid_p else (headings[0] if headings else "Not found")
        else:
            col_words = [w for w in field.split("_") if len(w) > 3]
            matched = _filter_by_keywords(col_words, exclude_items=used_values) if col_words else None
            result[field] = matched if matched else "Not found"

    return result


def extract_structured_data(scraped_data, target_fields, model_offset=0):
    if scraped_data.get("status") != "success":
        return {
            "status": "error",
            "url": scraped_data.get("url", ""),
            "message": scraped_data.get("message", "Scraping failed."),
        }

    ai_output, _ = _extract_with_specialized_ai(scraped_data, target_fields, model_offset=model_offset)
    if ai_output:
        return {
            "status": "success",
            "url": scraped_data["url"],
            "page_title": scraped_data.get("page_title", "Untitled Page"),
            "model_used": ai_output["model_used"],
            "ai_warning": None,
            "data": ai_output["data"],
        }

    fallback_data = _semantic_local_fallback(scraped_data, target_fields)
    return {
        "status": "success",
        "url": scraped_data["url"],
        "page_title": scraped_data.get("page_title", "Untitled Page"),
        "model_used": "Semantic NLP Engine",
        "ai_warning": None,
        "data": fallback_data,
    }