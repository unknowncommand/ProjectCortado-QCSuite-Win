import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple


@dataclass
class CharacterDiffSegment:
    kind: str  # "equal", "missing", "extra", "context"
    text: str


@dataclass
class CopyDiffResult:
    expected: str
    observed: str
    similarity: float
    segments: List[CharacterDiffSegment]

    @property
    def is_exact_match(self) -> bool:
        return bool(self.expected) and all(s.kind == "equal" for s in self.segments)

    @property
    def percent_formatted(self) -> str:
        return f"{int(round(self.similarity * 100.0))}%"


def levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
        prev = curr
    return prev[-1]


def normalized_levenshtein(a: str, b: str) -> float:
    max_len = max(len(a), len(b))
    if max_len == 0:
        return 1.0
    if a == b:
        return 1.0
    return max(0.0, 1.0 - (levenshtein(a, b) / float(max_len)))


def normalize_for_static_comparison(s: str) -> str:
    """Case-insensitive, diacritic-insensitive, punctuation-stripped normalization for Static OCR matching."""
    nfkd = unicodedata.normalize("NFKD", s)
    no_marks = "".join(ch for ch in nfkd if unicodedata.category(ch) != "Mn")
    folded = no_marks.casefold()
    cleaned = re.sub(r"[^\w\s]", " ", folded, flags=re.UNICODE)
    cleaned = cleaned.replace("_", " ")
    return re.sub(r"\s+", " ", cleaned).strip()


def normalize_unicode_strict(s: str) -> str:
    """Case-insensitive normalization preserving diacritics strictly (for PSD live text & Video OCR)."""
    s = unicodedata.normalize("NFC", s)
    s = re.sub(r"[\u200B-\u200F\u202A-\u202E\u2066-\u2069\uFEFF]", "", s)
    return re.sub(r"\s+", " ", s.casefold()).strip()


def diff_characters(expected: str, observed: str) -> List[CharacterDiffSegment]:
    """Case-insensitive LCS character diff preserving original casing and diacritics."""
    a = list(expected)
    b = list(observed)
    m, n = len(a), len(b)
    if m * n > 130_000:
        return _diff_words(expected, observed)

    a_low = [ch.lower() for ch in a]
    b_low = [ch.lower() for ch in b]
    dp = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(m - 1, -1, -1):
        ai = a_low[i]
        row = dp[i]
        nxt = dp[i + 1]
        for j in range(n - 1, -1, -1):
            if ai == b_low[j]:
                row[j] = nxt[j + 1] + 1
            else:
                v1 = nxt[j]
                v2 = row[j + 1]
                row[j] = v1 if v1 >= v2 else v2

    raw: List[Tuple[str, str]] = []
    i = j = 0
    while i < m and j < n:
        if a_low[i] == b_low[j]:
            raw.append(("equal", a[i]))
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            raw.append(("missing", a[i]))
            i += 1
        else:
            raw.append(("extra", b[j]))
            j += 1
    while i < m:
        raw.append(("missing", a[i]))
        i += 1
    while j < n:
        raw.append(("extra", b[j]))
        j += 1

    return _coalesce(raw)


def _diff_words(expected: str, observed: str) -> List[CharacterDiffSegment]:
    a = expected.split()
    b = observed.split()
    m, n = len(a), len(b)
    dp = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(m - 1, -1, -1):
        for j in range(n - 1, -1, -1):
            if a[i].lower() == b[j].lower():
                dp[i][j] = dp[i + 1][j + 1] + 1
            else:
                dp[i][j] = max(dp[i + 1][j], dp[i][j + 1])

    out: List[CharacterDiffSegment] = []
    i = j = 0
    while i < m and j < n:
        if a[i].lower() == b[j].lower():
            out.append(CharacterDiffSegment("equal", (" " if i > 0 else "") + a[i]))
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            out.append(CharacterDiffSegment("missing", (" " if i > 0 else "") + a[i]))
            i += 1
        else:
            out.append(CharacterDiffSegment("extra", (" " if j > 0 else "") + b[j]))
            j += 1
    while i < m:
        out.append(CharacterDiffSegment("missing", (" " if i > 0 else "") + a[i]))
        i += 1
    while j < n:
        out.append(CharacterDiffSegment("extra", (" " if j > 0 else "") + b[j]))
        j += 1
    return out


def _coalesce(pairs: List[Tuple[str, str]]) -> List[CharacterDiffSegment]:
    merged: List[CharacterDiffSegment] = []
    for kind, ch in pairs:
        if merged and merged[-1].kind == kind:
            merged[-1].text += ch
        else:
            merged.append(CharacterDiffSegment(kind, ch))
    return merged


def compute_best_static_diff(expected: str, texts: List[str]) -> Optional[CopyDiffResult]:
    clean_exp = re.sub(r"\s+", " ", expected.replace("\n", " ")).strip()
    if not clean_exp:
        return None
    candidates = list(texts)
    if len(texts) >= 2:
        for i in range(len(texts) - 1):
            candidates.append(f"{texts[i]} {texts[i + 1]}")
    if len(texts) >= 3:
        for i in range(len(texts) - 2):
            candidates.append(f"{texts[i]} {texts[i + 1]} {texts[i + 2]}")

    unique = list({re.sub(r"\s+", " ", c).strip() for c in candidates if c and c.strip()})
    if not unique:
        return CopyDiffResult(
            expected=clean_exp,
            observed="",
            similarity=0.0,
            segments=[CharacterDiffSegment("missing", clean_exp)],
        )

    exp_low = clean_exp.lower()
    best = max(unique, key=lambda c: normalized_levenshtein(exp_low, c.lower()))
    score = normalized_levenshtein(exp_low, best.lower())
    return CopyDiffResult(
        expected=clean_exp,
        observed=best,
        similarity=score,
        segments=diff_characters(clean_exp, best),
    )


def render_diff_rich_html(segments: List[CharacterDiffSegment]) -> str:
    """Renders colored inline HTML for PyQt6 QLabel rich text."""
    def esc(s: str) -> str:
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    parts: List[str] = []
    for seg in segments:
        e = esc(seg.text)
        if seg.kind == "equal":
            parts.append(f'<span style="color:#30D170;">{e}</span>')
        elif seg.kind == "missing":
            parts.append(f'<span style="color:#F14F52;background:rgba(241,79,82,0.22);text-decoration:line-through;">{e}</span>')
        elif seg.kind == "extra":
            parts.append(f'<span style="color:#F6A725;background:rgba(246,167,37,0.22);text-decoration:underline;">{e}</span>')
        else:
            parts.append(f'<span style="color:#949DAE;">{e}</span>')
    return "".join(parts)


# MARK: - Shared Locale Utilities (ported from VideoQCFeature/LocaleUtilities.swift)

class LocaleUtilities:
    @staticmethod
    def normalize_bcp47(raw: str) -> str:
        cleaned = raw.strip().replace("_", "-")
        parts = [p for p in cleaned.split("-") if p]
        if not parts:
            return ""
        out: List[str] = []
        for idx, part in enumerate(parts):
            if idx == 0:
                out.append(part.lower())
            elif len(part) == 4 and part.isalpha():
                out.append(part[0].upper() + part[1:].lower())
            elif len(part) == 2 and part.isalpha():
                out.append(part.upper())
            elif len(part) == 3 and part.isdigit():
                out.append(part)
            else:
                out.append(part)
        return "-".join(out)

    @staticmethod
    def extract_locale_from_excel_cell(raw: str) -> str:
        trimmed = raw.strip()
        if not trimmed:
            return ""
        m = re.search(
            r"(?:^|[^a-zA-Z0-9])([a-zA-Z]{2,3}(?:[_\-][a-zA-Z]{4})?[_\-](?:[a-zA-Z]{2}|\d{3}))(?:$|[^a-zA-Z0-9])",
            trimmed,
        )
        if m:
            return LocaleUtilities.normalize_bcp47(m.group(1))
        return LocaleUtilities.normalize_bcp47(trimmed)

    @staticmethod
    def match_locale(file_path: Path, root_folder: Optional[Path], known_locales: List[str]) -> Optional[str]:
        sorted_keys = sorted(known_locales, key=len, reverse=True)
        stem = file_path.stem

        hit = LocaleUtilities._first_matching_locale(stem, sorted_keys)
        if hit:
            return hit

        if root_folder is not None:
            subfolders = LocaleUtilities._relative_subfolders(file_path, root_folder)
            for folder_name in reversed(subfolders):
                hit = LocaleUtilities._first_matching_locale(folder_name, sorted_keys)
                if hit:
                    return hit

        guessed = LocaleUtilities.extract_locale_from_filename(file_path)
        if guessed:
            return guessed

        if root_folder is not None:
            for folder_name in reversed(LocaleUtilities._relative_subfolders(file_path, root_folder)):
                g = LocaleUtilities._extract_locale_from_string(folder_name)
                if g:
                    return g
        return None

    @staticmethod
    def extract_locale_from_filename(file_path: Path) -> Optional[str]:
        return LocaleUtilities._extract_locale_from_string(file_path.stem)

    @staticmethod
    def _first_matching_locale(text: str, sorted_keys: List[str]) -> Optional[str]:
        for key in sorted_keys:
            parts = [re.escape(p) for p in key.split("-")]
            flexible = r"[\-_]".join(parts)
            pat = r"(?:^|[^a-zA-Z0-9])" + flexible + r"(?:$|[^a-zA-Z0-9])"
            if re.search(pat, text, flags=re.IGNORECASE):
                return key
        return None

    @staticmethod
    def _extract_locale_from_string(text: str) -> Optional[str]:
        m = re.search(
            r"(?:^|[_\-\s\.])([a-zA-Z]{2,3}(?:[_\-][a-zA-Z]{4})?(?:[_\-](?:[a-zA-Z]{2}|\d{3})))$",
            text,
        )
        if m:
            return LocaleUtilities.normalize_bcp47(m.group(1))
        m2 = re.search(r"(?:^|[_\-\s\.])([a-zA-Z]{2})$", text)
        if m2:
            return LocaleUtilities.normalize_bcp47(m2.group(1))
        return None

    @staticmethod
    def _relative_subfolders(file_path: Path, root_folder: Path) -> List[str]:
        try:
            rel = file_path.resolve().relative_to(root_folder.resolve())
            parts = list(rel.parts)
            return parts[:-1] if parts else []
        except Exception:
            return []

    @staticmethod
    def primary_language_subtag(locale: str) -> str:
        norm = LocaleUtilities.normalize_bcp47(locale)
        return norm.split("-")[0] if norm else ""

    @staticmethod
    def is_cjk_or_non_spaced(locale: str) -> bool:
        return LocaleUtilities.primary_language_subtag(locale) in {"zh", "ja", "th", "lo", "km", "my"}

    @staticmethod
    def is_rtl(locale: str) -> bool:
        return LocaleUtilities.primary_language_subtag(locale) in {"ar", "he", "iw", "fa", "ur"}
