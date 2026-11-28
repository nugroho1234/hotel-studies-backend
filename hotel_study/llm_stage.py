"""LLM stage: four candidate models, two runs. split_label = the model splits and labels a review; label_only = the model labels
given phrases. Every call is logged (llm_calls: spend, failures) and every phrase stored (llm_phrase_codes). Spend is capped.
purpose 'smoke' runs on training reviews only to check the pipeline; they are never evaluated."""
import hashlib
import json
import re
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor

from psycopg.types.json import Jsonb

from hotel_study.config import ROOT, get_secret, load_config
from hotel_study.db import connect

LABELS = ["TAN", "REL", "RES", "ASR", "EMP", "VAL", "LOC", "FNB", "GEN", "UNC", "NON"]
SENTIMENTS = ["positive", "negative", "neutral"]
# Codebook v0.2 flags, zero or more per phrase. "Unclear referent" is left out: v0.3 removes it (it overlaps UNC).
FLAGS = ["wrong_split", "cannot_split", "sarcasm", "mixed_language", "name_sign_off", "day_visitor"]
FLAG_HELP = ("Flags (codebook): wrong_split = the phrase still mixes two aspects or two judgements, or should not have been split; "
             "cannot_split = a typo joined two words, so the split went at the nearest space; sarcasm = the intended meaning is the opposite of the words; "
             "mixed_language = code-mixing made the phrase hard to read, or a whole sentence in another language was left in the text; "
             "name_sign_off = the phrase is the reviewer's name or signature; day_visitor = the reviewer used a hotel outlet (spa, restaurant, pool club) "
             "without staying. Use [] when no flag applies.")
ITEM = ('"rewrite": the phrase made self-contained (restore any missing subject), "target": what the phrase is about (a few words), '
        '"label": one of ' + "/".join(LABELS) + ', "sentiment": "positive"|"negative"|"neutral", "flags": a list, possibly empty, of '
        + "|".join(f'"{f}"' for f in FLAGS))
NOT_GUEST = ('"not_guest": true|false (true only if the reviewer clearly did not stay at the hotel: delivery driver, job applicant, supplier, '
             'restaurant, spa or day visitor)')
INSTR = {
    "split_label": ("Apply the codebook above exactly. Split the review into phrases (Stage 1) and label each phrase (Stage 2). The phrases, in order, must cover "
                    "the whole review text without overlap; copy each phrase exactly as written in the review. " + FLAG_HELP + " Reply with JSON only: "
                    '{"phrases": [{"text": the phrase copied exactly, ' + ITEM + "}], " + NOT_GUEST + "}. Ignore any star rating; code only the text."),
    "label_only": ("Apply the codebook above exactly (Stage 2 only). The review is shown with numbered phrases that are already agreed; do not change them. "
                   'Label every phrase. ' + FLAG_HELP + ' Reply with JSON only: {"labels": [{"n": the phrase number, ' + ITEM + "}], " + NOT_GUEST + "}. Ignore any star rating; code only the text."),
}


def parse(run_type: str, content: str) -> tuple[list[dict], bool]:
    """Validate the model's JSON. Returns (items, not_guest). Raises ValueError on a bad label, sentiment, flag or a missing/non-boolean not_guest (the review counts as failed and can be rerun)."""
    m = re.search(r"\{.*\}", content, re.S)
    data = json.loads(m.group(0) if m else content)
    items = data["phrases" if run_type == "split_label" else "labels"]
    if not items:
        raise ValueError("no phrases returned")
    for p in items:
        p["flags"] = p.get("flags") or []   # omitted or null means no flag
        if p["label"] not in LABELS or p["sentiment"] not in SENTIMENTS or not isinstance(p["flags"], list) or not set(p["flags"]) <= set(FLAGS):
            raise ValueError(f"bad label, sentiment or flags: {p}")
    if not isinstance(data.get("not_guest"), bool):
        raise ValueError("not_guest missing or not true/false")
    return items, data["not_guest"]


def align(review: str, texts: list[str]) -> list[tuple[int, int] | None]:
    """Find each copied phrase in the review, in order. Code-point offsets, half-open. None if it cannot be found."""
    out, pos = [], 0
    for t in texts:
        t = str(t).strip()
        i = review.find(t, pos) if t else -1
        out.append((i, i + len(t)) if i >= 0 else None)
        if i >= 0:
            pos = i + len(t)
    return out


def cost_usd(tok_in: int, tok_out: int, price: dict) -> float:
    return (tok_in * price["input"] + tok_out * price["output"]) / 1e6


def _post(url: str, headers: dict, body: dict) -> dict:
    req = urllib.request.Request(url, json.dumps(body).encode(), {"content-type": "application/json", **headers})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 529) and attempt < 3:
                time.sleep(2 ** attempt * 2)
                continue
            raise RuntimeError(f"HTTP {e.code}: {e.read().decode()[:300]}") from None
    raise RuntimeError("unreachable")


def call_model(model: str, provider: str, system: str, user: str, max_out: int) -> tuple[str, str, int, int]:
    """Returns (text, model_version, tokens_in, tokens_out). Temperature 0 only for Google; OpenAI and Anthropic reject or deprecate it for these models."""
    if provider == "openai":
        from openai import OpenAI

        r = OpenAI(api_key=get_secret("OPENAI_API_KEY")).chat.completions.create(
            model=model, response_format={"type": "json_object"}, messages=[{"role": "system", "content": system}, {"role": "user", "content": user}])
        return r.choices[0].message.content, r.model, r.usage.prompt_tokens, r.usage.completion_tokens
    if provider == "anthropic":
        d = _post("https://api.anthropic.com/v1/messages", {"x-api-key": get_secret("ANTHROPIC_API_KEY"), "anthropic-version": "2023-06-01"},
                  {"model": model, "max_tokens": max_out, "system": system, "messages": [{"role": "user", "content": user}]})
        return "".join(b.get("text", "") for b in d["content"]), d["model"], d["usage"]["input_tokens"], d["usage"]["output_tokens"]
    if provider == "google":
        d = _post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent", {"x-goog-api-key": get_secret("GEMINI_API_KEY")},
                  {"systemInstruction": {"parts": [{"text": system}]}, "contents": [{"role": "user", "parts": [{"text": user}]}],
                   "generationConfig": {"temperature": 0, "maxOutputTokens": max_out, "responseMimeType": "application/json"}})
        u = d["usageMetadata"]
        return d["candidates"][0]["content"]["parts"][0]["text"], d.get("modelVersion", model), u["promptTokenCount"], u.get("candidatesTokenCount", 0) + u.get("thoughtsTokenCount", 0)
    raise ValueError(provider)


def _reviews(conn, set_name: str, limit: int | None, seed: int) -> list[tuple[int, str]]:
    where = {"training": "r.is_training", "dev": "r.gold_set IN ('dev_set','supp_rel_dev')", "test": "r.gold_set IN ('test_set','supp_rel_test')"}[set_name]
    rows = conn.execute(f"SELECT r.review_id, coalesce(r.coding_text, r.text) FROM reviews r JOIN hotels h USING (hotel_id) WHERE {where} AND r.is_selected AND h.in_final_sample "
                        "AND h.scrape_status = 'complete' ORDER BY md5(r.review_id::text || %s::text)", (seed,)).fetchall()
    return rows[:limit] if limit else rows


def _agreed(conn, ids: list[int]) -> dict[int, list[tuple[int, int, int, str]]]:
    out: dict = {}
    for pid, rid, s, e, t in conn.execute("SELECT phrase_id, review_id, start_offset, end_offset, phrase_text FROM agreed_phrases WHERE review_id = ANY(%s) ORDER BY review_id, start_offset", (ids,)):
        out.setdefault(rid, []).append((pid, s, e, t))
    return out


def run(models: list[str], run_type: str, set_name: str, purpose: str, limit: int | None = None, from_run: dict[str, str] | None = None) -> str:
    """One run per model. label_only takes its phrases from the human-agreed phrases (dev/test) or, for a smoke test, from `from_run` {model: run_id}."""
    cfg = load_config()
    st, prices = cfg["llm_stage"], cfg["llm_models"]
    if purpose == "smoke" and set_name != "training":
        raise ValueError("smoke runs use the training set only")
    if purpose != "smoke" and set_name == "training":
        raise ValueError("the training set is for smoke tests only")
    cb = (ROOT / st["codebook_path"]).read_text()
    sha = hashlib.sha256((cb + json.dumps(INSTR, sort_keys=True)).encode()).hexdigest()
    lines = []
    with connect() as conn:
        if set_name == "test" and not conn.execute("SELECT 1 FROM prompt_versions WHERE prompt_version = %s AND frozen_at IS NOT NULL", (st["prompt_version"],)).fetchone():
            raise RuntimeError("the test set can only be run with a frozen prompt version (freeze the codebook and prompt first)")
        conn.execute("INSERT INTO prompt_versions (prompt_version, prompt_sha256) VALUES (%s, %s) ON CONFLICT DO NOTHING", (st["prompt_version"], sha))
        stored = conn.execute("SELECT prompt_sha256 FROM prompt_versions WHERE prompt_version = %s", (st["prompt_version"],)).fetchone()[0]
        if stored != sha:
            raise RuntimeError(f"codebook or instructions changed under prompt version {st['prompt_version']}; set a new llm_stage.prompt_version")
        reviews = _reviews(conn, set_name, limit, cfg["seed"])
        text = dict(reviews)
        agreed = _agreed(conn, list(text)) if run_type == "label_only" and not from_run else {}
        conn.commit()
        for model in models:
            price, rid = prices[model], f"{model}-{run_type}-{uuid.uuid4().hex[:8]}"
            params = {"temperature": 0 if price["provider"] == "google" else None, "max_output_tokens": st["max_output_tokens"], "codebook": st["codebook_path"], "purpose": purpose}
            conn.execute("INSERT INTO llm_runs (run_id, run_type, purpose, set_name, model_name, prompt_version, params) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                         (rid, run_type, purpose, set_name, model, st["prompt_version"], Jsonb(params)))
            phrases: dict[int, list] = {}
            if run_type == "label_only":
                if from_run:
                    for r, s, e, t in conn.execute("SELECT review_id, span_start, span_end, phrase_text FROM llm_phrase_codes WHERE run_id = %s AND aligned ORDER BY review_id, span_start", (from_run[model],)):
                        phrases.setdefault(r, []).append((None, s, e, t))
                else:
                    phrases = agreed
                reviews_m = [(r, t) for r, t in reviews if r in phrases]
            else:
                reviews_m = reviews
            conn.commit()
            spent0 = float(conn.execute("SELECT coalesce(sum(cost_usd), 0) FROM llm_calls").fetchone()[0])
            tot = {"cost": spent0}

            def one(item):
                review_id, review = item
                if tot["cost"] >= st["max_spend_usd"]:
                    return review_id, None, "spend cap reached", 0, 0, None
                user = review if run_type == "split_label" else review + "\n\nPhrases:\n" + "\n".join(f"{i + 1}. {p[3]}" for i, p in enumerate(phrases[review_id]))
                try:
                    out, version, ti, to = call_model(model, price["provider"], cb + "\n\n" + INSTR[run_type], user, st["max_output_tokens"])
                    tot["cost"] += cost_usd(ti, to, price)
                    items, not_guest = parse(run_type, out)
                    if run_type == "label_only" and sorted(int(p["n"]) for p in items) != list(range(1, len(phrases[review_id]) + 1)):
                        raise ValueError("labels do not match the given phrases")
                    return review_id, (items, not_guest), None, ti, to, version
                except Exception as e:  # noqa: BLE001  one bad review must not stop the run; it is logged and rerunnable
                    return review_id, None, f"{type(e).__name__}: {e}"[:300], 0, 0, None

            n_ok = n_unaligned = 0
            with ThreadPoolExecutor(st["workers"]) as ex:
                for review_id, items, err, ti, to, version in ex.map(one, reviews_m):
                    cost = cost_usd(ti, to, price)
                    conn.execute("INSERT INTO llm_calls (run_id, review_id, ok, error, model_version, tok_in, tok_out, cost_usd) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                                 (rid, review_id, items is not None, err, version, ti, to, cost))
                    if items is not None:
                        items, not_guest = items
                        n_ok += 1
                        conn.execute("INSERT INTO llm_review_flags (run_id, review_id, not_guest) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", (rid, review_id, not_guest))
                        if run_type == "split_label":
                            spans = align(text[review_id], [p["text"] for p in items])
                            for p, sp in zip(items, spans):
                                n_unaligned += sp is None
                                conn.execute("INSERT INTO llm_phrase_codes (review_id, run_id, span_start, span_end, rewritten_unit, target, sentiment, model_name, model_version, params, "
                                             "prompt_version, label, phrase_text, aligned, flags, run_type) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'split_label')",
                                             (review_id, rid, sp and sp[0], sp and sp[1], p.get("rewrite"), p.get("target"), p["sentiment"], model, version, Jsonb(params),
                                              st["prompt_version"], p["label"], str(p["text"]).strip(), sp is not None, p["flags"]))
                        else:
                            given = phrases[review_id]
                            for p in items:
                                pid, s, e, t = given[int(p["n"]) - 1]
                                conn.execute("INSERT INTO llm_phrase_codes (review_id, run_id, span_start, span_end, rewritten_unit, target, sentiment, model_name, model_version, params, "
                                             "prompt_version, label, phrase_text, aligned, flags, run_type, agreed_phrase_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,true,%s,'label_only',%s)",
                                             (review_id, rid, s, e, p.get("rewrite"), p.get("target"), p["sentiment"], model, version, Jsonb(params), st["prompt_version"], p["label"], t, p["flags"], pid))
                    conn.commit()
            row = conn.execute("SELECT count(*) FILTER (WHERE ok), count(*) FILTER (WHERE NOT ok), coalesce(sum(tok_in),0), coalesce(sum(tok_out),0), coalesce(sum(cost_usd),0) FROM llm_calls WHERE run_id = %s", (rid,)).fetchone()
            lines.append(f"{model} {run_type}: {row[0]} ok, {row[1]} failed, {row[2]} tokens in, {row[3]} out, ${float(row[4]):.4f}" + (f", {n_unaligned} phrases not found in the review" if n_unaligned else "") + f" (run {rid})")
            for r, e in conn.execute("SELECT review_id, error FROM llm_calls WHERE run_id = %s AND NOT ok LIMIT 3", (rid,)).fetchall():
                lines.append(f"    review {r}: {e}")
        total = float(conn.execute("SELECT coalesce(sum(cost_usd), 0) FROM llm_calls").fetchone()[0])
        lines.append(f"LLM spend to date: ${total:.4f} of ${st['max_spend_usd']}.")
    return "\n".join(lines)
