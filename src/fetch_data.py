"""
Recolha de dados a partir de várias fontes gratuitas/documentadas.

Filosofia (igual à do bot de futebol): nunca inventar. Se uma fonte falhar
ou não tiver o dado, a função devolve None / lista vazia e quem chama regista
isso como "dado em falta" — nunca preenche com um palpite.

Fontes usadas (todas gratuitas, todas documentadas — nada de scraping
não-oficial tipo Sofascore):

1. RapidAPI "Tennis API - ATP/WTA/ITF" (matchstat) -> fonte PRIMÁRIA de
   fixtures (que jogos existem) + info de torneio (tier/piso), com cache
   local para poupar pedidos (plano free = 50/dia).
2. The Odds API      -> fonte SECUNDÁRIA/opcional, só para odds de mercado
   quando o jogo também aparecer lá (por nomes dos jogadores). Nunca decide
   que jogos existem — isso sub-representava torneios menores (ex: Umag).
3. TennisMyLife       -> histórico rico ATP, WTA e Challenger (dataset
                          "vivo", incluindo torneios em curso). Cada resposta
                          válida atualiza uma última cópia boa operacional;
                          uma falha transitória não apaga o histórico.
                          NOTA sobre licença: a documentação deles refere-se
                          como inspirada no tennis_atp do Sackmann (CC
                          BY-NC-SA — não comercial). Não confirmámos os
                          termos exatos de uso da própria TennisMyLife; para
                          uso pessoal como este projeto não é preocupação,
                          mas antes de qualquer uso comercial, ler os termos
                          deles diretamente em stats.tennismylife.org.
4. Jeff Sackmann GitHub -> fallback histórico ATP/WTA. Licença CC BY-NC-SA.
5. Cache local tennis-data.co.uk -> histórico legado de resultados + odds.
                          A produção não automatiza downloads dessa fonte;
                          só lê cópias previamente obtidas de forma legítima.
6. Valuebetennis      -> histórico ATP/Challenger de resultados e odds desde
                         2021, publicado sob CC BY 4.0. Abertura e fecho são
                         preservados separadamente; fecho é a referência
                         descritiva preferida e abertura o fallback rotulado.
"""

from __future__ import annotations

import difflib
import io
import json
import math
import os
import re
import threading
import time
import tempfile
import unicodedata
from collections import Counter
from contextlib import contextmanager
from urllib.parse import quote, urljoin, urlparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Mapping, Optional

import pandas as pd
import requests

from .cache_store import JsonCacheStore
from . import competition_evidence, competition_registry, market_integrity
from . import valuebetennis_history
from .market_ledger import payload_sha256
from .config import (
    ALLOWED_TOURNAMENT_TIERS,
    FIXTURES_CACHE_MAX_AGE_HOURS,
    FIXTURES_CACHE_PATH,
    FORCED_TOURNAMENT_IDS,
    HISTORY_YEARS_TO_LOAD,
    LOOKAHEAD_HOURS_MAX,
    LOOKAHEAD_HOURS_MIN,
    MAX_FIXTURE_PAGES,
    ODDS_API_TENNIS_SPORT_KEYS,
    THE_ODDS_API_MAX_COMPETITIONS_PER_RUN,
    THE_ODDS_API_ENABLED,
    RAPIDAPI_BASE,
    RAPIDAPI_BACKFILL_GLOBAL_CEILING,
    RAPIDAPI_HOST,
    RAPIDAPI_MAX_CALLS_PER_DAY,
    RAPIDAPI_MAX_CALLS_PER_RUN,
    SURFACES,
    TOURNAMENT_CACHE_PATH,
    TOURNAMENT_FIXTURES_PAGE_SIZE,
    TOURS_TO_FOLLOW,
    TRACKED_TOURNAMENT_IDS,
)

_PLAYER_CACHE_STORE = JsonCacheStore("data/cache")
_SYSTEM_HISTORY_SNAPSHOTS_PATH = (
    Path(__file__).resolve().parents[1] / "data" / "calibration_snapshots.json"
)
_CANONICAL_SNAPSHOT_ODDS_CACHE: dict[str, list[dict]] = {}


def _player_cache_path(tour: str, player_id: int):
    return _PLAYER_CACHE_STORE.entity_path(
        "players",
        str(tour).strip().lower(),
        f"{int(player_id)}.json",
    )


def _read_player_cache_entry(
    tour: str,
    player_id: int,
    entry_name: str,
    max_age_hours: float,
):
    try:
        return _PLAYER_CACHE_STORE.get_entry(
            _player_cache_path(tour, player_id),
            entry_name,
            max_age_hours=max_age_hours,
        )
    except (OSError, TypeError, ValueError):
        return None


def _write_player_cache_entry(
    tour: str,
    player_id: int,
    entry_name: str,
    data,
) -> None:
    if data is None:
        return
    try:
        _PLAYER_CACHE_STORE.set_entry(
            _player_cache_path(tour, player_id),
            entry_name,
            data,
            metadata={
                "tour": str(tour).strip().lower(),
                "player_id": int(player_id),
            },
        )
    except (OSError, TypeError, ValueError):
        pass


RAPIDAPI_KEY = os.environ.get("RAPIDAPI_KEY", "")
_RAPIDAPI_HEADERS = {
    "X-RapidAPI-Key": RAPIDAPI_KEY,
    "X-RapidAPI-Host": RAPIDAPI_HOST,
}

# Contador de chamadas à RapidAPI por execução.
_RAPIDAPI_CALL_COUNT = {"n": 0}
_RAPIDAPI_ENDPOINT_CALLS: dict[str, int] = {}
_RAPIDAPI_PURPOSE_CALLS: dict[str, int] = {}
_RAPIDAPI_CONTEXT_ENDPOINT_CALLS: dict[str, dict[str, int]] = {}
_RAPIDAPI_CALL_CONTEXT = threading.local()
_RAPIDAPI_IDENTITY_SHARED_CALLS: dict[str, int] = {}
_RAPIDAPI_RECORDED_TODAY = {"n": 0}
_RAPIDAPI_BUDGET_EXCEEDED = {"value": False}
_RAPIDAPI_BACKFILL_BUDGET_EXCEEDED = {"value": False}
RAPIDAPI_MIN_INTERVAL = 0.35
_RAPIDAPI_LAST_CALL = {"t": 0.0}
_RAPIDAPI_LOCK = threading.Lock()
RAPIDAPI_USAGE_PATH = os.environ.get("RAPIDAPI_USAGE_PATH", "data/rapidapi_usage_log.json")
RAPIDAPI_INFLIGHT_PATH = os.environ.get("RAPIDAPI_INFLIGHT_PATH", "data/rapidapi_usage_inflight.json")
RAPIDAPI_CHECKPOINT_EVERY = 10


class RapidAPIBudgetExceeded(RuntimeError):
    """A execução atingiu o orçamento configurado antes do pedido seguinte."""


class RapidAPIBackfillBudgetExceeded(RapidAPIBudgetExceeded):
    """O backfill atingiu o teto subordinado, preservando a reserva operacional."""


def _load_recorded_today_calls() -> int:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    try:
        with open(RAPIDAPI_USAGE_PATH, "r", encoding="utf-8") as handle:
            history = json.load(handle)
        recorded = sum(
            int(item.get("calls") or 0)
            for item in history
            if str(item.get("timestamp", "")).startswith(today)
        )
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        recorded = 0
    try:
        with open(RAPIDAPI_INFLIGHT_PATH, "r", encoding="utf-8") as handle:
            inflight = json.load(handle)
        if str(inflight.get("timestamp", "")).startswith(today):
            recorded += int(inflight.get("calls") or 0)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        pass
    return recorded


def _write_rapidapi_checkpoint() -> None:
    path = RAPIDAPI_INFLIGHT_PATH
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    temp = f"{path}.tmp"
    with open(temp, "w", encoding="utf-8") as handle:
        json.dump({"timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                   "calls": _RAPIDAPI_CALL_COUNT["n"]}, handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, path)


def persist_rapidapi_usage(*, status: str, matches: int = 0) -> dict:
    """Fecha o checkpoint numa entrada histórica, incluindo runs falhadas."""
    entry = {"timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
             "calls": get_rapidapi_call_count(), "matches": int(matches), "status": status,
             "purpose_calls": get_rapidapi_purpose_counts()}
    try:
        with open(RAPIDAPI_USAGE_PATH, "r", encoding="utf-8") as handle:
            history = json.load(handle)
        if not isinstance(history, list):
            history = []
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        history = []
    os.makedirs(os.path.dirname(RAPIDAPI_USAGE_PATH) or ".", exist_ok=True)
    temp = f"{RAPIDAPI_USAGE_PATH}.tmp"
    with open(temp, "w", encoding="utf-8") as handle:
        json.dump((history + [entry])[-365:], handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, RAPIDAPI_USAGE_PATH)
    try:
        os.remove(RAPIDAPI_INFLIGHT_PATH)
    except FileNotFoundError:
        pass
    return entry


def clear_rapidapi_checkpoint() -> None:
    try:
        os.remove(RAPIDAPI_INFLIGHT_PATH)
    except FileNotFoundError:
        pass


def _reserve_rapidapi_call(*, purpose: str = "operational") -> None:
    """Reserva atomicamente uma chamada real, incluindo tentativas após 429."""
    if purpose not in {"operational", "backfill"}:
        raise ValueError(f"Propósito RapidAPI inválido: {purpose!r}")
    projected_run = _RAPIDAPI_CALL_COUNT["n"] + 1
    projected_day = _RAPIDAPI_RECORDED_TODAY["n"] + projected_run
    if purpose == "backfill" and projected_day > RAPIDAPI_BACKFILL_GLOBAL_CEILING:
        _RAPIDAPI_BACKFILL_BUDGET_EXCEEDED["value"] = True
        raise RapidAPIBackfillBudgetExceeded(
            "Ceiling histórico RapidAPI atingido; reserva operacional preservada "
            f"(dia={projected_day - 1}/{RAPIDAPI_BACKFILL_GLOBAL_CEILING})."
        )
    if (
        projected_run > RAPIDAPI_MAX_CALLS_PER_RUN
        or projected_day > RAPIDAPI_MAX_CALLS_PER_DAY
    ):
        _RAPIDAPI_BUDGET_EXCEEDED["value"] = True
        raise RapidAPIBudgetExceeded(
            "Orçamento RapidAPI atingido "
            f"(execução={_RAPIDAPI_CALL_COUNT['n']}/{RAPIDAPI_MAX_CALLS_PER_RUN}, "
            f"dia={projected_day - 1}/{RAPIDAPI_MAX_CALLS_PER_DAY})."
        )
    _RAPIDAPI_CALL_COUNT["n"] = projected_run
    _RAPIDAPI_PURPOSE_CALLS[purpose] = _RAPIDAPI_PURPOSE_CALLS.get(purpose, 0) + 1
    if projected_run == 1 or projected_run % RAPIDAPI_CHECKPOINT_EVERY == 0:
        _write_rapidapi_checkpoint()


def _rapidapi_get(url, *, rapidapi_purpose: str = "operational", **kwargs):
    """Wrapper único com orçamento, contador real, anti-429 e retry.

    CORREÇÃO (16/08/2026): reconstruído a partir dos testes do Hugo depois
    de um conflito de fusão ter substituído este ficheiro por uma versão
    mais antiga. Agora também repete em 503 (indisponível) e em timeout
    (antes só repetia em 429), e respeita o cabeçalho "Retry-After" do
    429 quando presente (antes ignorava-o sempre, usando um tempo fixo).
    """
    resp = None
    for tentativa in range(3):
        with _RAPIDAPI_LOCK:
            _reserve_rapidapi_call(purpose=rapidapi_purpose)
            endpoint = urlparse(str(url)).path
            _RAPIDAPI_ENDPOINT_CALLS[endpoint] = _RAPIDAPI_ENDPOINT_CALLS.get(endpoint, 0) + 1
            context = str(getattr(_RAPIDAPI_CALL_CONTEXT, "label", None) or "shared")
            context_endpoints = _RAPIDAPI_CONTEXT_ENDPOINT_CALLS.setdefault(context, {})
            context_endpoints[endpoint] = context_endpoints.get(endpoint, 0) + 1
            elapsed = time.monotonic() - _RAPIDAPI_LAST_CALL["t"]
            if elapsed < RAPIDAPI_MIN_INTERVAL:
                time.sleep(RAPIDAPI_MIN_INTERVAL - elapsed)
            _RAPIDAPI_LAST_CALL["t"] = time.monotonic()
        try:
            resp = requests.get(url, headers=_RAPIDAPI_HEADERS, timeout=REQUEST_TIMEOUT, **kwargs)
        except requests.Timeout:
            if tentativa < 2:
                print(f"[aviso] RapidAPI timeout — a repetir (tentativa {tentativa + 1})...")
                continue
            raise
        if resp.status_code == 429:
            retry_after = resp.headers.get("Retry-After")
            if retry_after is not None:
                try:
                    espera = float(retry_after)
                except (TypeError, ValueError):
                    espera = 2 * (tentativa + 1)
            else:
                espera = 2 * (tentativa + 1)
            print(f"[aviso] RapidAPI 429 (rate limit) — a aguardar {espera}s e a repetir...")
            time.sleep(espera)
            continue
        if resp.status_code == 503:
            espera = 2 * (tentativa + 1)
            print(f"[aviso] RapidAPI 503 (indisponível) — a aguardar {espera}s e a repetir...")
            time.sleep(espera)
            continue
        return resp
    return resp


def get_rapidapi_call_count() -> int:
    return _RAPIDAPI_CALL_COUNT["n"]


def get_rapidapi_recorded_today_calls() -> int:
    return _RAPIDAPI_RECORDED_TODAY["n"]


def get_rapidapi_endpoint_counts() -> dict[str, int]:
    return dict(sorted(_RAPIDAPI_ENDPOINT_CALLS.items()))


def _rapidapi_endpoint_family(endpoint: str) -> str:
    if "/extend/api/event/get/" in endpoint or "/extend/api/events/upcoming/" in endpoint:
        return "event_identity"
    if "/extend/api/" in endpoint and "odds" in endpoint:
        return "market_odds"
    if (
        "/ms-api/upcoming/matches/" in endpoint
        or "/fixtures/tournament/" in endpoint
        or re.search(r"/(?:atp|wta)/fixtures/\d{4}-\d{2}-\d{2}$", endpoint)
    ):
        return "fixture_discovery"
    if "/tournament/info/" in endpoint:
        return "tournament_metadata"
    if any(token in endpoint for token in (
        "/h2h/", "/player/past-matches/", "/ranking/singles/",
        "/player/perf-breakdown/", "/tournament/player/",
    )):
        return "statistical_enrichment"
    return "other"


def _endpoint_family_counts(endpoints: dict[str, int]) -> dict[str, int]:
    families: dict[str, int] = {}
    for endpoint, calls in endpoints.items():
        family = _rapidapi_endpoint_family(endpoint)
        families[family] = families.get(family, 0) + int(calls)
    return dict(sorted(families.items()))


def get_rapidapi_endpoint_family_counts() -> dict[str, int]:
    return _endpoint_family_counts(_RAPIDAPI_ENDPOINT_CALLS)


@contextmanager
def rapidapi_call_context(label: object):
    """Atribui chamadas feitas pela thread atual a um tier ou fase.

    Discovery e índices partilhados permanecem no bucket ``shared``; não são
    duplicados artificialmente por jogo. O contexto nunca altera orçamento ou
    comportamento das chamadas.
    """
    previous = getattr(_RAPIDAPI_CALL_CONTEXT, "label", None)
    _RAPIDAPI_CALL_CONTEXT.label = str(label or "shared")
    try:
        yield
    finally:
        if previous is None:
            try:
                del _RAPIDAPI_CALL_CONTEXT.label
            except AttributeError:
                pass
        else:
            _RAPIDAPI_CALL_CONTEXT.label = previous


def get_rapidapi_call_context_metrics() -> dict[str, dict]:
    """Resumo agregado para comparar custo Challenger e main-tour."""
    result = {}
    for label, endpoints in sorted(_RAPIDAPI_CONTEXT_ENDPOINT_CALLS.items()):
        copied = dict(sorted(endpoints.items()))
        result[label] = {
            "calls": sum(copied.values()),
            "by_endpoint_family": _endpoint_family_counts(copied),
        }
    return result


def get_rapidapi_purpose_counts() -> dict[str, int]:
    return dict(sorted(_RAPIDAPI_PURPOSE_CALLS.items()))


def get_rapidapi_identity_metrics() -> dict:
    """Resumo auditavel da ponte fixture -> eventId, sem expor odds.

    As chamadas aos feeds partilhados sao contabilizadas por tour; as chamadas
    ``event/get`` pertencem ao jogo que as originou. Assim evitamos atribuir a
    cada jogo o custo inteiro de um indice carregado uma unica vez.
    """
    matches = [dict(item) for item in _RAPIDAPI_EVENT_LOOKUP_DIAGNOSTICS.values()]
    by_tour: dict[str, dict] = {}
    for item in matches:
        tour = str(item.get("tour") or "unknown").casefold()
        row = by_tour.setdefault(tour, {
            "matches": 0, "verified": 0, "unverified": 0,
            "rejected": 0, "lookup_attempts": 0, "fallback_calls": 0,
            "cache_hits": 0, "cache_misses": 0,
            "index_resolutions": 0, "persistent_cache_hits": 0,
            "in_run_cache_hits": 0, "fallback_after_miss": 0,
            "unavailable_by_reason": {},
        })
        row["matches"] += 1
        status = str(item.get("availability_status") or "UNAVAILABLE").upper()
        if status == "VERIFIED":
            row["verified"] += 1
        elif status == "REJECTED":
            row["rejected"] += 1
        else:
            row["unverified"] += 1
        row["lookup_attempts"] += int(item.get("lookup_attempts") or 0)
        row["fallback_calls"] += int(item.get("identity_api_calls") or 0)
        resolution_path = item.get("resolution_path")
        row["index_resolutions"] += int(resolution_path == "index")
        row["persistent_cache_hits"] += int(resolution_path == "persistent_cache")
        row["in_run_cache_hits"] += int(resolution_path == "in_run_cache")
        row["fallback_after_miss"] += int(resolution_path == "fallback_after_miss")
        row["cache_hits"] += int(resolution_path in {"persistent_cache", "in_run_cache"})
        row["cache_misses"] += int(item.get("cache_status") == "MISS")
        reason = item.get("unavailable_reason")
        if reason:
            reasons = row["unavailable_by_reason"]
            reasons[str(reason)] = reasons.get(str(reason), 0) + 1
    for tour, calls in _RAPIDAPI_IDENTITY_SHARED_CALLS.items():
        by_tour.setdefault(tour, {
            "matches": 0, "verified": 0, "unverified": 0, "rejected": 0,
            "lookup_attempts": 0, "fallback_calls": 0, "cache_hits": 0,
            "cache_misses": 0, "index_resolutions": 0,
            "persistent_cache_hits": 0, "in_run_cache_hits": 0,
            "fallback_after_miss": 0, "unavailable_by_reason": {},
        })["shared_index_calls"] = calls
    total_hits = sum(item["cache_hits"] for item in by_tour.values())
    total_misses = sum(item["cache_misses"] for item in by_tour.values())
    return {
        "fallback_attempt_cap_per_match": RAPIDAPI_EVENT_FALLBACK_MAX_ATTEMPTS,
        "by_tour": dict(sorted(by_tour.items())),
        "matches": sorted(matches, key=lambda item: str(item.get("match_key") or "")),
        "cache_hit_rate": round(total_hits / (total_hits + total_misses), 4)
        if total_hits + total_misses else None,
    }


def reset_rapidapi_call_count() -> None:
    global _ALL_UPCOMING_EVENTS_CACHE, _UPCOMING_DISCOVERY_SUCCESSFUL_RESPONSES
    _RAPIDAPI_CALL_COUNT["n"] = 0
    _RAPIDAPI_ENDPOINT_CALLS.clear()
    _RAPIDAPI_PURPOSE_CALLS.clear()
    _RAPIDAPI_CONTEXT_ENDPOINT_CALLS.clear()
    _RAPIDAPI_IDENTITY_SHARED_CALLS.clear()
    _RAPIDAPI_EVENT_LOOKUP_DIAGNOSTICS.clear()
    _RAPIDAPI_RECORDED_TODAY["n"] = _load_recorded_today_calls()
    _RAPIDAPI_BUDGET_EXCEEDED["value"] = False
    _RAPIDAPI_BACKFILL_BUDGET_EXCEEDED["value"] = False
    _ALL_UPCOMING_EVENTS_CACHE = None
    _UPCOMING_DISCOVERY_FAILURES.clear()
    _UPCOMING_DISCOVERY_SUCCESSFUL_RESPONSES = 0
    _reset_discovery_diagnostics()
    _write_rapidapi_checkpoint()


def rapidapi_budget_exceeded() -> bool:
    return _RAPIDAPI_BUDGET_EXCEEDED["value"]


def rapidapi_backfill_budget_exceeded() -> bool:
    return _RAPIDAPI_BACKFILL_BUDGET_EXCEEDED["value"]


_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
}

TENNISMYLIFE_FILES_ENDPOINT = "https://stats.tennismylife.org/api/data-files"
SACKMANN_SOURCES_ATP = [
    "https://raw.githubusercontent.com/JeffSackmann/tennis_atp/master",
    "https://cdn.jsdelivr.net/gh/JeffSackmann/tennis_atp@master",
]
SACKMANN_SOURCES_WTA = [
    "https://raw.githubusercontent.com/JeffSackmann/tennis_wta/master",
    "https://cdn.jsdelivr.net/gh/JeffSackmann/tennis_wta@master",
]
SACKMANN_RAW_BASE = SACKMANN_SOURCES_ATP[0]
SACKMANN_RAW_BASE_WTA = SACKMANN_SOURCES_WTA[0]

REQUEST_TIMEOUT = 20

RAPIDAPI_EXTEND_BASE = f"{RAPIDAPI_BASE}/extend/api"
# URL do "All Upcoming Matches" — devolve {"total","matches"} com odds
# embutidas (player.odd). Path confirmado pelo curl real da RapidAPI:
#   /tennis/v2/ms-api/upcoming/matches?tournament=...&limit=...&page=...
# (NÃO é /extend/api/events/upcoming — esse devolve 'results' sem as odds.)
RAPIDAPI_ALL_UPCOMING_URL = f"{RAPIDAPI_BASE}/ms-api/upcoming/matches"
# Teto de páginas ao carregar o all-upcoming (100 jogos/página). 20 = 2000
# jogos, cobre qualquer dia com folga. Evita loop infinito se a API não
# sinalizar bem a última página.
_ALL_UPCOMING_MAX_PAGES = 20
# O fallback individual existe apenas para cobrir lacunas pontuais dos dois
# indices upcoming. Nunca volta a fazer o produto cartesiano nomes x ordem x
# datas que consumiu 126 chamadas para dois jogos WTA na run 34508878112.
RAPIDAPI_EVENT_FALLBACK_MAX_ATTEMPTS = 6

# Índice de eventos da camada Extend da RapidAPI.
# As fixtures normais usam o ID principal do jogo (match ID), enquanto os
# endpoints de odds usam o eventId da camada Extend. O índice faz a ponte
# entre os dois sem ter de chamar /event/get individualmente para cada jogo.
_RAPIDAPI_EVENT_INDEX: dict[str, dict] = {}
_RAPIDAPI_EVENT_INDEX_READY: set[str] = set()
_RAPIDAPI_ODDS_CACHE: dict[str, Optional[dict]] = {}
_RAPIDAPI_FRESH_ODDS_CACHE: dict[str, Optional[dict]] = {}
_RAPIDAPI_EVENT_LOOKUP_CACHE: dict[str, Optional[dict]] = {}
_RAPIDAPI_EVENT_LOOKUP_DIAGNOSTICS: dict[str, dict] = {}
_RAPIDAPI_EMBEDDED_ODDS: dict[str, dict] = {}  # odds vindas da lista upcoming
_ALL_UPCOMING_EVENTS_CACHE: Optional[list[dict]] = None  # cache desta execução
# Mantém a causa de uma descoberta impossibilitada. Uma lista vazia só é
# legítima quando os feeds responderam com sucesso; não pode esconder 400/500.
_UPCOMING_DISCOVERY_FAILURES: list[str] = []
_UPCOMING_DISCOVERY_SUCCESSFUL_RESPONSES = 0
DISCOVERY_SUCCESS_WITH_MATCHES = "SUCCESS_WITH_MATCHES"
DISCOVERY_SUCCESS_EMPTY = "SUCCESS_EMPTY"
DISCOVERY_SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
_DISCOVERY_DIAGNOSTICS: dict = {
    "discovery_sources": {},
    "discovery_selected_source": None,
    "discovery_status": DISCOVERY_SOURCE_UNAVAILABLE,
    "tournament_filter_by_tour": {},
}
_MARKET_OBSERVATION_STORE = JsonCacheStore("data/cache")
# A ponte fixture ID -> eventId é devolvida por ``event/get`` e é necessária
# para interpretar od1/od2 do ``recent-odds``. Persistimos apenas uma ponte
# cuja identidade foi verificada (os dois jogadores e a hora); nunca odds.
# Isto evita que uma falha transitória do endpoint de pesquisa por nomes faça
# desaparecer um preço operacional que o bot já tinha associado corretamente.
_EVENT_IDENTITY_STORE = JsonCacheStore("data/cache")
_EVENT_IDENTITY_PATH = _EVENT_IDENTITY_STORE.entity_path("rapidapi_event_identity.json")
# Fila mínima e persistente para mercados que a própria RapidAPI ainda não
# publicou. Não guarda odds nem faz inferências: conserva apenas a fixture
# necessária para uma reconsulta leve posterior.
_PENDING_MARKET_STORE = JsonCacheStore("data/cache")
_PENDING_MARKET_PATH = _PENDING_MARKET_STORE.entity_path("pending_market_checks.json")
# O feed pre-match do plano PRO não expõe a hora da casa. Conservamos uma
# linhagem mínima por evento para distinguir uma captura realmente nova de
# uma fotografia que o fornecedor continua a repetir entre execuções.
_RAPIDAPI_QUOTE_LINEAGE_STORE = JsonCacheStore("data/cache")
_RAPIDAPI_QUOTE_LINEAGE_PATH = _RAPIDAPI_QUOTE_LINEAGE_STORE.entity_path(
    "rapidapi_quote_lineage.json"
)
_RAPIDAPI_LEDGER_LINEAGE_INDEX: dict[str, dict[tuple[str, str], list[dict]]] = {}
try:
    RAPIDAPI_UNCHANGED_QUOTE_MAX_AGE_SECONDS = int(
        os.environ.get("RAPIDAPI_UNCHANGED_QUOTE_MAX_AGE_SECONDS", str(6 * 60 * 60))
    )
except (TypeError, ValueError):
    RAPIDAPI_UNCHANGED_QUOTE_MAX_AGE_SECONDS = 6 * 60 * 60

ODDS_API_KEY = os.environ.get("ODDS_API_KEY", "")
ODDS_API_BASE = "https://api.the-odds-api.com/v4"
ODDS_API_MAX_AGE_SECONDS = 15 * 60
_THE_ODDS_EVENTS: dict[str, list[dict]] = {}
_THE_ODDS_INDEX_READY: set[str] = set()

# Compatibilidade do monitor SHADOW: este limiar continua a classificar o
# metadado temporal devolvido pelos endpoints auxiliares. Não é um requisito
# de frescura nem um bloqueio para o pricing principal `recent-odds`, pois a
# auditoria CHANGE-2026-08-30-010 demonstrou que `addTime` pode ficar parado.
RAPIDAPI_FRESH_MARKET_MAX_AGE_SECONDS = 15 * 60


def _odds_capture_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_utc_datetime(value: object) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _rapidapi_ledger_lineage_index(
    root: Optional[Path] = None,
) -> dict[tuple[str, str], list[dict]]:
    """Indexa uma vez as observações RapidAPI já persistidas no ledger ativo."""
    ledger_root = Path(root or "data/market_ledger")
    cache_key = str(ledger_root.resolve())
    if root is None and cache_key in _RAPIDAPI_LEDGER_LINEAGE_INDEX:
        return _RAPIDAPI_LEDGER_LINEAGE_INDEX[cache_key]
    index: dict[tuple[str, str], list[dict]] = {}
    observations_dir = ledger_root / "observations"
    for ledger_path in sorted(observations_dir.glob("*.jsonl")):
        try:
            lines = ledger_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                observation = json.loads(line)
            except (TypeError, json.JSONDecodeError):
                continue
            source = observation.get("source") or {}
            if str(source.get("provider") or "").casefold() != "rapidapi":
                continue
            event = observation.get("event") or {}
            event_id = str(
                event.get("provider_event_id") or event.get("match_id") or ""
            ).strip()
            tour = str(event.get("tour") or "unknown").casefold()
            captured = _parse_utc_datetime(
                (observation.get("capture") or {}).get("captured_at_utc")
            )
            selections = observation.get("selections") or []
            try:
                quote_odds = sorted(
                    (
                        str(selection.get("name") or "").casefold().strip(),
                        float(selection.get("raw_decimal_odd")),
                    )
                    for selection in selections
                    if selection.get("name")
                )
            except (TypeError, ValueError):
                continue
            if not event_id or captured is None or len(quote_odds) != 2:
                continue
            fingerprint = payload_sha256({
                "event_id": event_id,
                "odds": quote_odds,
            })
            index.setdefault((tour, event_id), []).append({
                "captured_at_utc": captured,
                "quote_fingerprint": fingerprint,
            })
    for records in index.values():
        unique = {
            (record["captured_at_utc"], record["quote_fingerprint"]): record
            for record in records
        }
        records[:] = sorted(
            unique.values(), key=lambda record: record["captured_at_utc"]
        )
    if root is None:
        _RAPIDAPI_LEDGER_LINEAGE_INDEX[cache_key] = index
    return index


def _rapidapi_ledger_lineage_seed(
    tour: str,
    event_id: str,
    fingerprint: str,
    captured: datetime,
    *,
    ledger_root: Optional[Path] = None,
) -> Optional[dict]:
    """Recupera a sequência imediatamente anterior da mesma quote no ledger."""
    records = [
        record
        for record in _rapidapi_ledger_lineage_index(ledger_root).get(
            (tour, event_id), []
        )
        if record["captured_at_utc"] < captured
    ]
    if not records:
        return None
    if records[-1]["quote_fingerprint"] != fingerprint:
        return {"status": "QUOTE_CHANGED"}
    run = []
    for record in reversed(records):
        if record["quote_fingerprint"] != fingerprint:
            break
        run.append(record)
    first_seen = min(record["captured_at_utc"] for record in run)
    return {
        "status": "UNCHANGED",
        "first_seen_at_utc": first_seen,
        "observation_count": len(run),
        "bootstrap_source": "market_ledger",
    }


def _rapidapi_quote_lineage(
    match: dict,
    odds: dict,
    source: dict,
    *,
    store: Optional[JsonCacheStore] = None,
    path: Optional[Path] = None,
    max_unchanged_age_seconds: Optional[int] = None,
    ledger_root: Optional[Path] = None,
) -> dict:
    """Classifica uma quote sem timestamp pela sua linhagem entre execuções."""
    custom_store = store is not None or path is not None
    store = store or _RAPIDAPI_QUOTE_LINEAGE_STORE
    path = path or _RAPIDAPI_QUOTE_LINEAGE_PATH
    threshold = (
        RAPIDAPI_UNCHANGED_QUOTE_MAX_AGE_SECONDS
        if max_unchanged_age_seconds is None
        else max(0, int(max_unchanged_age_seconds))
    )
    event_id = str(source.get("event_id") or "").strip()
    tour = str(match.get("_tour") or match.get("tour") or "unknown").casefold()
    captured_text = str(source.get("captured_at_utc") or _odds_capture_timestamp())
    captured = _parse_utc_datetime(captured_text) or datetime.now(timezone.utc)
    quote_material = {
        "event_id": event_id,
        "odds": sorted(
            (str(player).casefold().strip(), float(odd))
            for player, odd in odds.items()
        ),
    }
    fingerprint = payload_sha256(quote_material)
    key = f"{tour}:{event_id}"
    result = {
        "status": "FIRST_OBSERVATION",
        "quote_fingerprint": fingerprint,
        "first_seen_at_utc": captured.isoformat(timespec="seconds"),
        "last_seen_at_utc": captured.isoformat(timespec="seconds"),
        "unchanged_age_seconds": 0,
        "observation_count": 1,
        "operationally_current": True,
    }
    if not event_id:
        result.update({
            "status": "EVENT_ID_UNAVAILABLE",
            "operationally_current": False,
        })
        return result
    try:
        previous = store.get_entry(path, key, max_age_hours=24 * 7)
        ledger_seed = None
        if ledger_root is not None or not custom_store:
            ledger_seed = _rapidapi_ledger_lineage_seed(
                tour,
                event_id,
                fingerprint,
                captured,
                ledger_root=ledger_root,
            )
        if isinstance(previous, dict) and previous.get("quote_fingerprint") == fingerprint:
            first_seen = _parse_utc_datetime(previous.get("first_seen_at_utc")) or captured
            if ledger_seed and ledger_seed.get("status") == "UNCHANGED":
                first_seen = min(first_seen, ledger_seed["first_seen_at_utc"])
            age_seconds = max(0, int((captured - first_seen).total_seconds()))
            count = max(1, int(previous.get("observation_count") or 1)) + 1
            if ledger_seed and ledger_seed.get("status") == "UNCHANGED":
                count = max(count, int(ledger_seed["observation_count"]) + 1)
            too_old = count >= 2 and age_seconds >= threshold
            result.update({
                "status": (
                    "UNCHANGED_BEYOND_VERIFIABLE_WINDOW"
                    if too_old else "UNCHANGED_WITHIN_VERIFIABLE_WINDOW"
                ),
                "first_seen_at_utc": first_seen.isoformat(timespec="seconds"),
                "unchanged_age_seconds": age_seconds,
                "observation_count": count,
                "operationally_current": not too_old,
            })
            if ledger_seed and ledger_seed.get("status") == "UNCHANGED":
                result["bootstrap_source"] = "market_ledger"
        elif isinstance(previous, dict):
            result["status"] = "QUOTE_CHANGED"
        elif ledger_seed and ledger_seed.get("status") == "UNCHANGED":
            first_seen = ledger_seed["first_seen_at_utc"]
            age_seconds = max(0, int((captured - first_seen).total_seconds()))
            count = int(ledger_seed["observation_count"]) + 1
            too_old = count >= 2 and age_seconds >= threshold
            result.update({
                "status": (
                    "UNCHANGED_BEYOND_VERIFIABLE_WINDOW"
                    if too_old else "UNCHANGED_WITHIN_VERIFIABLE_WINDOW"
                ),
                "first_seen_at_utc": first_seen.isoformat(timespec="seconds"),
                "unchanged_age_seconds": age_seconds,
                "observation_count": count,
                "operationally_current": not too_old,
                "bootstrap_source": "market_ledger",
            })
        elif ledger_seed and ledger_seed.get("status") == "QUOTE_CHANGED":
            result["status"] = "QUOTE_CHANGED"
        store.set_entry(
            path,
            key,
            {**result, "raw_payload_sha256": source.get("raw_payload_sha256")},
            metadata={"purpose": "RapidAPI timestamp-free quote freshness guard"},
        )
    except (OSError, TypeError, ValueError):
        # A persistência é observabilidade auxiliar. A sua indisponibilidade
        # não transforma automaticamente todos os mercados em pendentes.
        result["status"] = "LINEAGE_STORE_UNAVAILABLE"
    return result


def _odds_cache_age_seconds(captured_at_utc: object) -> Optional[int]:
    try:
        captured = datetime.fromisoformat(str(captured_at_utc).replace("Z", "+00:00"))
        if captured.tzinfo is None:
            captured = captured.replace(tzinfo=timezone.utc)
        return max(0, int((datetime.now(timezone.utc) - captured.astimezone(timezone.utc)).total_seconds()))
    except (TypeError, ValueError):
        return None


def _event_match_key(player1_id, player2_id, tournament_id, round_id=None):
    if player1_id is None or player2_id is None or tournament_id is None:
        return None
    parts = [str(player1_id), str(player2_id), str(tournament_id)]
    if round_id is not None:
        parts.append(str(round_id))
    return "-".join(parts)


def _event_match_id_orientation(node: dict, match: dict) -> Optional[str]:
    """Confirma a fixture pelo ``matchId`` estrutural do fornecedor.

    O endpoint Extend pode abreviar os nomes apresentados. Nessa situação,
    nomes textuais não são uma base segura para ligar odds. O ``matchId`` é a
    chave estrutural ``player1-player2-tournament-round`` da própria API; só
    aceitamos uma igualdade exata (incluindo a orientação dos jogadores),
    nunca uma aproximação por nomes.
    """
    candidate_key = str(node.get("matchId") or node.get("match_id") or "").strip()
    if not candidate_key:
        return None
    p1 = match.get("player1") or {}
    p2 = match.get("player2") or {}
    pid1 = match.get("player1Id", p1.get("id"))
    pid2 = match.get("player2Id", p2.get("id"))
    tournament_id = match.get("tournamentId") or match.get("tournament_id")
    round_id = match.get("roundId") or match.get("round_id")
    direct = {
        _event_match_key(pid1, pid2, tournament_id, round_id),
        _event_match_key(pid1, pid2, tournament_id),
    }
    reverse = {
        _event_match_key(pid2, pid1, tournament_id, round_id),
        _event_match_key(pid2, pid1, tournament_id),
    }
    if candidate_key in direct:
        return "direct"
    if candidate_key in reverse:
        return "reverse"
    return None


def _event_person_id(value: object) -> Optional[str]:
    if not isinstance(value, dict):
        return None
    for key in ("id", "playerId", "player_id", "participantId", "participant_id"):
        candidate = value.get(key)
        if candidate not in (None, ""):
            return str(candidate)
    return None


def _event_player_id_orientation(node: dict, match: dict) -> Optional[str]:
    """Compara os dois IDs estaveis quando ambos os feeds os fornecem."""
    left = node.get("participant1") or node.get("player1") or node.get("home")
    right = node.get("participant2") or node.get("player2") or node.get("away")
    candidate_a = _event_person_id(left) or next((
        str(node[key]) for key in ("participant1Id", "participant1_id", "player1Id", "player1_id", "homeId")
        if node.get(key) not in (None, "")
    ), None)
    candidate_b = _event_person_id(right) or next((
        str(node[key]) for key in ("participant2Id", "participant2_id", "player2Id", "player2_id", "awayId")
        if node.get(key) not in (None, "")
    ), None)
    p1, p2 = match.get("player1") or {}, match.get("player2") or {}
    expected_a = match.get("player1Id", p1.get("id"))
    expected_b = match.get("player2Id", p2.get("id"))
    if expected_a in (None, "") or expected_b in (None, ""):
        return None
    expected_ids = {str(expected_a), str(expected_b)}
    candidate_ids = {value for value in (candidate_a, candidate_b) if value is not None}
    # Mesmo um ID parcial contraditório é evidência suficiente para rejeitar
    # o node. Nunca deixamos os nomes sobrepor um conflito factual de ID.
    if candidate_ids and not candidate_ids.issubset(expected_ids):
        return "mismatch"
    if None in (candidate_a, candidate_b):
        return None
    if (candidate_a, candidate_b) == (str(expected_a), str(expected_b)):
        return "direct"
    if (candidate_a, candidate_b) == (str(expected_b), str(expected_a)):
        return "reverse"
    return "mismatch"


def _event_names_key(player1: str, player2: str) -> tuple[str, str]:
    """Chave bilateral para uma identidade de evento, com aliases auditados.

    Isto não é fuzzy matching: só nomes explicitamente revistos são
    canónicos aqui. Mantemos a dupla de participantes, a data e o estado
    pré-live como condições obrigatórias antes de aceitar qualquer odd.
    """
    return tuple(sorted((_rapidapi_event_identity_name(player1), _rapidapi_event_identity_name(player2))))


def _rapidapi_event_cache_key(match: dict) -> str:
    """Chave persistente de uma fixture, sem usar nomes aproximados."""
    fixture_id = match.get("id")
    if fixture_id not in (None, ""):
        return f"fixture:{fixture_id}"
    p1 = str((match.get("player1") or {}).get("name") or "").strip()
    p2 = str((match.get("player2") or {}).get("name") or "").strip()
    return f"pair:{'|'.join(_event_names_key(p1, p2))}:{str(match.get('date') or '')[:10]}"


def _fixture_start_utc(match: dict) -> Optional[datetime]:
    return _event_start(match.get("date"))


def _cached_event_record_for_match(match: dict) -> Optional[dict]:
    """Lê uma associação anterior, apenas se ainda provar a mesma fixture."""
    try:
        saved = _EVENT_IDENTITY_STORE.get_entry(
            _EVENT_IDENTITY_PATH,
            _rapidapi_event_cache_key(match),
            max_age_hours=168,
        )
    except (OSError, ValueError):
        return None
    if not isinstance(saved, dict) or not saved.get("event_id"):
        return None
    p1 = str((match.get("player1") or {}).get("name") or "").strip()
    p2 = str((match.get("player2") or {}).get("name") or "").strip()
    if _event_names_key(saved.get("participant1", ""), saved.get("participant2", "")) != _event_names_key(p1, p2):
        return None
    fixture_start = _fixture_start_utc(match)
    saved_start = _event_start(saved.get("event_start"))
    if fixture_start and saved_start and abs((fixture_start - saved_start).total_seconds()) > 36 * 3600:
        return None
    return {
        "valid": True,
        "event_id": str(saved["event_id"]),
        "participant1": str(saved["participant1"]),
        "participant2": str(saved["participant2"]),
        "event_status": "scheduled",
        "event_start": saved_start.isoformat() if saved_start else None,
        "identity_cache": "verified_persistent",
        "identity_source": "verified_persistent",
        # Legacy cache rows intentionally remain usable for pricing but have
        # no strong identity basis. Identity v2 fails closed until a newly
        # validated record supplies this field.
        "event_identity_validation_basis": saved.get(
            "event_identity_validation_basis"
        ),
    }


def _persist_event_record(match: dict, record: dict) -> None:
    """Guarda apenas uma associação já validada por ``event/get``."""
    if not record.get("valid") or not record.get("event_id"):
        return
    try:
        _EVENT_IDENTITY_STORE.set_entry(
            _EVENT_IDENTITY_PATH,
            _rapidapi_event_cache_key(match),
            {
                "event_id": str(record["event_id"]),
                "participant1": str(record["participant1"]),
                "participant2": str(record["participant2"]),
                "event_start": record.get("event_start"),
                "event_identity_validation_basis": record.get(
                    "event_identity_validation_basis"
                ),
            },
            metadata={"purpose": "verified RapidAPI event identity; no odds"},
        )
    except (OSError, ValueError):
        # Cache é uma otimização. Uma falha de escrita não pode bloquear odds.
        return


def _pending_market_match(match: dict) -> dict:
    """Serializa só os campos necessários para voltar a consultar um mercado."""
    fields = ("id", "_tour", "date", "player1Id", "player2Id", "tournamentId", "roundId")
    saved = {field: match.get(field) for field in fields if match.get(field) not in (None, "")}
    for side in ("player1", "player2"):
        player = match.get(side) or {}
        saved[side] = {
            key: player.get(key) for key in ("id", "name") if player.get(key) not in (None, "")
        }
    return saved


def register_pending_market_check(match: dict, provenance: Optional[dict], *, available: bool) -> None:
    """Regista o estado de uma consulta de mercado para retry sem reanálise.

    A fila é deliberadamente *fail-open*: se a cache não puder ser escrita, a
    execução principal continua. Eventos rejeitados por já estarem live nunca
    entram na fila, porque uma nova consulta não pode torná-los pré-live.
    """
    if not isinstance(provenance, dict):
        return
    reason = str(provenance.get("unavailable_reason") or "")
    if reason in {"event_not_prelive", "event_time_mismatch"}:
        return
    key = _rapidapi_event_cache_key(match)
    try:
        previous = _PENDING_MARKET_STORE.get_entry(
            _PENDING_MARKET_PATH, key, max_age_hours=168,
        ) or {}
        now = _odds_capture_timestamp()
        data = {
            "match": _pending_market_match(match),
            "status": "RESOLVED" if available else "PENDING",
            "reason": None if available else (reason or "market_unavailable"),
            "first_seen_at_utc": previous.get("first_seen_at_utc") or now,
            "last_checked_at_utc": now,
            "attempts": int(previous.get("attempts") or 0) + (0 if available else 1),
        }
        if available:
            data["resolved_at_utc"] = now
        _PENDING_MARKET_STORE.set_entry(
            _PENDING_MARKET_PATH, key, data,
            metadata={"purpose": "lightweight pre-live market retry; no odds stored"},
        )
    except (OSError, ValueError, TypeError):
        return


def _reset_discovery_diagnostics() -> None:
    _DISCOVERY_DIAGNOSTICS.clear()
    _DISCOVERY_DIAGNOSTICS.update({
        "discovery_sources": {},
        "discovery_selected_source": None,
        "discovery_status": DISCOVERY_SOURCE_UNAVAILABLE,
        "discovery_partial": False,
        "tournament_filter_by_tour": {},
    })


def _record_discovery_source(
    source: str,
    status: str,
    *,
    matches: int = 0,
    reason_code: Optional[str] = None,
    http_status: Optional[int] = None,
    **details,
) -> None:
    """Regista apenas telemetria estrutural; nunca inclui payloads ou secrets."""
    record = {"status": status, "matches": max(0, int(matches or 0))}
    if reason_code:
        record["reason_code"] = str(reason_code)
    if http_status is not None:
        record["http_status"] = int(http_status)
    record.update({key: value for key, value in details.items() if value is not None})
    _DISCOVERY_DIAGNOSTICS["discovery_sources"][source] = record


def get_discovery_diagnostics() -> dict:
    """Cópia serializável do estado de descoberta da execução atual."""
    return {
        "discovery_sources": {
            source: dict(record)
            for source, record in _DISCOVERY_DIAGNOSTICS["discovery_sources"].items()
        },
        "discovery_selected_source": _DISCOVERY_DIAGNOSTICS.get(
            "discovery_selected_source"
        ),
        "discovery_status": _DISCOVERY_DIAGNOSTICS.get(
            "discovery_status", DISCOVERY_SOURCE_UNAVAILABLE
        ),
        "discovery_partial": bool(
            _DISCOVERY_DIAGNOSTICS.get("discovery_partial", False)
        ),
        "tournament_filter_by_tour": {
            tour: {
                **dict(values),
                "rejected_by_tier": dict(values.get("rejected_by_tier") or {}),
            }
            for tour, values in (
                _DISCOVERY_DIAGNOSTICS.get("tournament_filter_by_tour") or {}
            ).items()
        },
        "upcoming_fixture_reconciliation": dict(
            _DISCOVERY_DIAGNOSTICS.get("upcoming_fixture_reconciliation") or {}
        ),
    }


def discovery_unavailable() -> bool:
    """Verdadeiro só quando nenhuma fonte factual produziu calendário fiável."""
    return (
        _DISCOVERY_DIAGNOSTICS.get("discovery_status")
        == DISCOVERY_SOURCE_UNAVAILABLE
    )


def upcoming_discovery_failed() -> bool:
    """Compatibilidade legacy: indica falha total dos feeds upcoming."""
    return bool(_UPCOMING_DISCOVERY_FAILURES) and _UPCOMING_DISCOVERY_SUCCESSFUL_RESPONSES == 0


def _discovery_error_details(exc: Exception) -> tuple[str, Optional[int]]:
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if isinstance(exc, requests.Timeout):
        return "TIMEOUT", status
    if status is not None:
        return f"HTTP_{status}", int(status)
    if isinstance(exc, (ValueError, TypeError)):
        return "INVALID_RESPONSE", None
    return "REQUEST_ERROR", None


def _discovery_rows(payload: object, *keys: str) -> list:
    if not isinstance(payload, dict):
        raise ValueError("discovery payload must be an object")
    present = [key for key in keys if key in payload]
    if not present:
        raise ValueError("discovery payload has no supported rows field")
    rows = next((payload.get(key) for key in present if payload.get(key) is not None), [])
    if not isinstance(rows, list):
        raise ValueError("discovery rows must be a list")
    if any(not isinstance(row, dict) for row in rows):
        raise ValueError("discovery rows must contain objects")
    return rows


def _is_bad_request(exc: Exception) -> bool:
    """Reconhece o HTTP 400 sem depender do formato do cliente Requests."""
    response = getattr(exc, "response", None)
    return getattr(response, "status_code", None) == 400 or "400" in str(exc)


def _get_upcoming_page(url: str, *, page: int, limit: int):
    """Pede uma página e degrada para o endpoint sem paginação se necessário.

    A RapidAPI já aceitou ``page``/``limit`` nestes paths, mas em 01-09-2026
    passou a devolver 400. A resposta sem query continua válida e contém a
    primeira página; é preferível a concluir incorretamente que não há jogos.
    """
    try:
        response = _rapidapi_get(url, params={"page": page, "limit": limit})
        response.raise_for_status()
        return response, True
    except requests.RequestException as exc:
        if page != 1 or not _is_bad_request(exc):
            raise
        print(f"[aviso] {url} rejeitou page/limit (HTTP 400); a repetir sem paginação.")
        response = _rapidapi_get(url)
        response.raise_for_status()
        return response, False


def _fetch_extend_upcoming_events(tour: str) -> list[dict]:
    """
    Carrega os eventos upcoming para obter as ODDS EMBUTIDAS (player.odd) e
    também o TORNEIO de cada jogo (tournament.id/name/rankId) — usado pela
    descoberta automática de torneios (discover_tracked_tournaments).
    Usa PRIMEIRO o "All Upcoming Matches" — devolve {"total", "matches"} com
    as odds embutidas em cada jogo (confirmado: traz ATP e WTA, incluindo os
    jogos que o by-tour não indexava). Só cai no by-tour se o All falhar.
    O parâmetro `tour` mantém-se por compatibilidade, mas o All traz tudo.

    Cacheado nesta execução (_ALL_UPCOMING_EVENTS_CACHE): tanto a descoberta
    de torneios como a indexação de odds precisam deste mesmo feed — sem
    cache, duplicaria ~6 pedidos paginados por execução.
    """
    global _ALL_UPCOMING_EVENTS_CACHE, _UPCOMING_DISCOVERY_SUCCESSFUL_RESPONSES
    if _ALL_UPCOMING_EVENTS_CACHE is not None:
        return _ALL_UPCOMING_EVENTS_CACHE

    if not RAPIDAPI_KEY:
        for source in ("upcoming_atp", "upcoming_wta", "upcoming_legacy_all"):
            _record_discovery_source(
                source, DISCOVERY_SOURCE_UNAVAILABLE,
                reason_code="MISSING_API_KEY",
            )
        _ALL_UPCOMING_EVENTS_CACHE = []
        return []

    _UPCOMING_DISCOVERY_FAILURES.clear()
    _UPCOMING_DISCOVERY_SUCCESSFUL_RESPONSES = 0
    events: list[dict] = []

    # --- FONTE PRINCIPAL: Upcoming Matches por tour (tem matches + odds embutidas) ---
    # Confirmado por teste real: o endpoint SEM tour no path só devolve ATP.
    # O tour é um SEGMENTO DE PATH, não um query param:
    #   /tennis/v2/ms-api/upcoming/matches/atp
    #   /tennis/v2/ms-api/upcoming/matches/wta
    # Por isso é preciso uma chamada (paginada) por cada tour.
    # NOTA: o campo "total" da resposta é o tamanho da PÁGINA (=limit), não o
    # total de jogos — por isso NÃO serve como condição de paragem.
    LIMIT = 100
    for t in ("atp", "wta"):
        page = 1
        tour_events: list[dict] = []
        source_failed = False
        failure_reason = None
        failure_http_status = None
        while page <= _ALL_UPCOMING_MAX_PAGES:
            url = f"{RAPIDAPI_ALL_UPCOMING_URL}/{t}"
            try:
                resp, pagination_supported = _get_upcoming_page(
                    url, page=page, limit=LIMIT,
                )
                _UPCOMING_DISCOVERY_SUCCESSFUL_RESPONSES += 1
                payload = resp.json()
                page_results = _discovery_rows(payload, "matches")
                captured_at_utc = _odds_capture_timestamp()
                if page == 1:
                    _chaves = list(payload.keys()) if isinstance(payload, dict) else type(payload).__name__
                    print(f"[diag] all-upcoming/{t}: HTTP {resp.status_code}, "
                          f"chaves={_chaves}, total={payload.get('total')}, "
                          f"matches_pag1={len(page_results)}, url={url}")
                novos = []
                for event in page_results:
                    if isinstance(event, dict):
                        event = dict(event)
                        event["_tour"] = t
                        event["_raw_payload_sha256"] = payload_sha256(event)
                        event["_odds_captured_at_utc"] = captured_at_utc
                        event["_odds_endpoint"] = url
                        novos.append(event)
                tour_events.extend(novos)
                # parar quando a página vier vazia ou incompleta (última página)
                if not pagination_supported or len(page_results) < LIMIT or not novos:
                    break
                page += 1
            except (requests.RequestException, ValueError, TypeError) as exc:
                _UPCOMING_DISCOVERY_FAILURES.append(f"all-upcoming/{t}: {exc}")
                failure_reason, failure_http_status = _discovery_error_details(exc)
                source_failed = True
                print(f"[aviso] falha a obter all-upcoming/{t} (pág {page}) para odds: {exc}")
                break
        print(f"[diag] all-upcoming/{t}: {len(tour_events)} jogos carregados em {page} página(s).")
        events.extend(tour_events)
        if source_failed:
            _record_discovery_source(
                f"upcoming_{t}", DISCOVERY_SOURCE_UNAVAILABLE,
                matches=len(tour_events), reason_code=failure_reason,
                http_status=failure_http_status, partial=bool(tour_events),
            )
        else:
            _record_discovery_source(
                f"upcoming_{t}",
                DISCOVERY_SUCCESS_WITH_MATCHES if tour_events else DISCOVERY_SUCCESS_EMPTY,
                matches=len(tour_events), pages=page,
            )

    primary_records = _DISCOVERY_DIAGNOSTICS["discovery_sources"]
    primary_complete = all(
        primary_records.get(f"upcoming_{t}", {}).get("status")
        != DISCOVERY_SOURCE_UNAVAILABLE
        for t in ("atp", "wta")
    )
    if primary_complete or events:
        _ALL_UPCOMING_EVENTS_CACHE = events
        return events

    # --- FALLBACK: by-tour (estrutura antiga, caso o All falhe) ---
    print(f"[diag] all-upcoming vazio — a tentar by-tour {tour}.")
    page = 1
    while True:
        url = f"{RAPIDAPI_EXTEND_BASE}/events/upcoming/{tour}"
        try:
            resp, pagination_supported = _get_upcoming_page(
                url, page=page, limit=100,
            )
            _UPCOMING_DISCOVERY_SUCCESSFUL_RESPONSES += 1
            payload = resp.json()
            page_results = _discovery_rows(payload, "matches", "results", "events")
            captured_at_utc = _odds_capture_timestamp()
            if page == 1:
                _chaves = list(payload.keys()) if isinstance(payload, dict) else type(payload).__name__
                print(f"[diag] upcoming/{tour}: HTTP {resp.status_code}, "
                      f"chaves={_chaves}, matches={len(page_results)}, url={url}")
            for event in page_results:
                if isinstance(event, dict):
                    event = dict(event)
                    event["_raw_payload_sha256"] = payload_sha256(event)
                    event["_odds_captured_at_utc"] = captured_at_utc
                    event["_odds_endpoint"] = url
                    events.append(event)
            total = payload.get("total")
            if (not pagination_supported or not page_results
                    or (isinstance(total, int) and len(events) >= total)):
                break
            page += 1
            if page > MAX_FIXTURE_PAGES:
                break
        except (requests.RequestException, ValueError, TypeError) as exc:
            _UPCOMING_DISCOVERY_FAILURES.append(f"upcoming/{tour}: {exc}")
            reason, http_status = _discovery_error_details(exc)
            _record_discovery_source(
                "upcoming_legacy_all", DISCOVERY_SOURCE_UNAVAILABLE,
                matches=len(events), reason_code=reason,
                http_status=http_status, partial=bool(events),
            )
            print(f"[aviso] falha a obter eventos upcoming {tour}: {exc}")
            break
    if "upcoming_legacy_all" not in _DISCOVERY_DIAGNOSTICS["discovery_sources"]:
        _record_discovery_source(
            "upcoming_legacy_all",
            DISCOVERY_SUCCESS_WITH_MATCHES if events else DISCOVERY_SUCCESS_EMPTY,
            matches=len(events), pages=page,
        )
    _ALL_UPCOMING_EVENTS_CACHE = events
    return events


def _fetch_extend_event_bridge_records(tour: str) -> list[dict]:
    """Obtém a lista Extend pré-live, usada apenas como ponte de identidade.

    Ao contrário do feed ``ms-api/upcoming`` (que é útil para observação mas
    não autoriza pricing), este endpoint expõe ``eventId``/participantes da
    camada que serve ``recent-odds``. Não lemos odds daqui: usamos unicamente
    a associação verificável entre a fixture e o evento.
    """
    if not RAPIDAPI_KEY or tour not in {"atp", "wta"}:
        return []
    events: list[dict] = []
    calls_before = get_rapidapi_call_count()
    page = 1
    while page <= _ALL_UPCOMING_MAX_PAGES:
        url = f"{RAPIDAPI_EXTEND_BASE}/events/upcoming/{tour}"
        try:
            response, pagination_supported = _get_upcoming_page(url, page=page, limit=100)
            payload = response.json() or {}
            rows = payload.get("matches") or payload.get("results") or payload.get("events") or []
            if page == 1:
                print(f"[diag] extend-events/{tour}: HTTP {response.status_code}, "
                      f"events_pag1={len(rows) if isinstance(rows, list) else 0}, url={url}")
            if not isinstance(rows, list):
                break
            events.extend(row for row in rows if isinstance(row, dict))
            if not pagination_supported or len(rows) < 100 or not rows:
                break
            page += 1
        except requests.RequestException as exc:
            print(f"[aviso] falha a obter extend-events/{tour} para identidade de odds: {exc}")
            break
    _RAPIDAPI_IDENTITY_SHARED_CALLS[tour] = (
        _RAPIDAPI_IDENTITY_SHARED_CALLS.get(tour, 0)
        + get_rapidapi_call_count() - calls_before
    )
    return events


def _prepare_rapidapi_event_bridge(matches: list[dict]) -> None:
    """Indexa eventIds atuais só após validar IDs/jogadores, hora e estado.

    A ordem e deliberada: reutiliza primeiro o feed ``ms-api/upcoming`` ja
    carregado pela descoberta; so depois consulta o indice Extend por tour.
    """
    bridge_marker = "__EVENT_BRIDGE__"
    if bridge_marker in _RAPIDAPI_EVENT_INDEX_READY:
        return

    def _index_match(match: dict, candidates: list[dict], source: str, *, require_explicit_event_id: bool) -> bool:
        for candidate in candidates:
            # Quando o feed inclui ``matchId`` verificável, essa é a
            # identidade mais forte e pode prevalecer sobre texto abreviado.
            record = (_validated_event_record_by_match_id(
                          candidate, match,
                          require_explicit_event_id=require_explicit_event_id,
                      )
                      or _validated_event_record(
                          candidate, match,
                          require_explicit_event_id=require_explicit_event_id,
                      ))
            if not record or not record.get("valid"):
                continue
            record = dict(record)
            record["identity_index_source"] = source
            fixture_id = match.get("id")
            if fixture_id not in (None, ""):
                _RAPIDAPI_EVENT_INDEX[f"{match.get('_tour')}:fixture:{fixture_id}"] = record
            p1 = match.get("player1") or {}
            p2 = match.get("player2") or {}
            pid1 = match.get("player1Id", p1.get("id"))
            pid2 = match.get("player2Id", p2.get("id"))
            tid = match.get("tournamentId") or match.get("tournament_id")
            rid = match.get("roundId") or match.get("round_id")
            tour = str(match.get("_tour") or "").casefold()
            for key in (_event_match_key(pid1, pid2, tid, rid), _event_match_key(pid2, pid1, tid, rid)):
                if key:
                    _RAPIDAPI_EVENT_INDEX[f"{tour}:{key}"] = record
            # O vínculo foi validado com o mesmo contrato usado pelo pricing.
            # Guardá-lo permite que reruns futuros evitem nova procura.
            _persist_event_record(match, record)
            return True
        return False

    indexed = 0
    for tour in sorted({str(item.get("_tour") or "").casefold() for item in matches} & {"atp", "wta"}):
        upcoming_candidates = [
            item for item in (_ALL_UPCOMING_EVENTS_CACHE or [])
            # O feed consolidado é pedido como ``all`` e, em algumas
            # respostas, não identifica o circuito em cada row. A validação
            # bilateral abaixo continua a impedir cruzamentos ATP/WTA.
            if str(item.get("_tour") or "all").casefold() in {tour, "all"}
        ]
        tour_matches = [item for item in matches if str(item.get("_tour") or "").casefold() == tour]
        unresolved = []
        for match in tour_matches:
            if _index_match(
                match, upcoming_candidates, "embedded_upcoming",
                require_explicit_event_id=True,
            ):
                indexed += 1
            else:
                unresolved.append(match)

        # Só existe custo adicional de índice Extend quando o feed já pago da
        # descoberta não contém uma ponte eventId verificável.
        if unresolved:
            extend_candidates = _fetch_extend_event_bridge_records(tour)
            for match in unresolved:
                if _index_match(
                    match, extend_candidates, "extend_upcoming",
                    require_explicit_event_id=False,
                ):
                    indexed += 1
    _RAPIDAPI_EVENT_INDEX_READY.add(bridge_marker)
    print(f"[info] RapidAPI event bridge: {indexed}/{len(matches)} fixture(s) com eventId verificado.")


def prepare_rapidapi_odds_index(matches: list[dict]) -> None:
    """
    Prepara, uma vez por execução, as odds de cada jogo a partir da lista de
    upcoming events da RapidAPI. As odds vêm EMBUTIDAS em cada evento
    (player1.odd / player2.odd), por isso lemo-las diretamente daqui — sem
    precisar de cruzar eventId nem de uma segunda chamada ao recent-odds
    (que era o que falhava para alguns jogos). Indexadas por par de apelidos.
    """
    global _RAPIDAPI_EVENT_INDEX_READY

    # O all-upcoming traz TODOS os tours de uma vez — por isso carregamos UMA
    # só vez (não por tour), evitando descarregar centenas de jogos em
    # duplicado. Indexamos tudo na chave global "*:{key}" e também por tour.
    if "__ALL__" not in _RAPIDAPI_EVENT_INDEX_READY:
        events = _fetch_extend_upcoming_events("all")
        def _odd(pl, kkey, ev):
            o = pl.get("odd")
            if o is None:
                o = (ev.get("odds") or {}).get(kkey)
            try:
                o = float(o)
                return o if o > 1 else None
            except (TypeError, ValueError):
                return None
        n_indexados = 0
        for event in events:
            p1 = event.get("player1") or {}
            p2 = event.get("player2") or {}
            n1, n2 = p1.get("name", ""), p2.get("name", "")
            if not n1 or not n2:
                continue
            oa = _odd(p1, "k1", event)
            ob = _odd(p2, "k2", event)
            if oa is None or ob is None:
                continue
            key = _odds_names_key(n1, n2)
            if key:
                registo = {
                    "n1": n1, "n2": n2, "o1": oa, "o2": ob,
                    # Os IDs deste mesmo feed são uma prova de identidade
                    # mais forte do que a grafia exibida do nome. Guardamo-los
                    # para não perder uma quote válida só porque o fornecedor
                    # encurtou, inverteu ou transliterou um nome.
                    "p1_id": p1.get("id") or p1.get("playerId"),
                    "p2_id": p2.get("id") or p2.get("playerId"),
                    # Este ID é do mesmo registo que contém os dois jogadores
                    # e as duas odds. É necessário para um fallback operacional
                    # auditável quando recent-odds fica indisponível.
                    "event_id": event.get("eventId") or event.get("event_id") or event.get("id"),
                    "captured_at_utc": event.get("_odds_captured_at_utc"),
                    "endpoint": event.get("_odds_endpoint"),
                    "raw_payload_sha256": event.get("_raw_payload_sha256"),
                }
                _RAPIDAPI_EMBEDDED_ODDS[f"*:{key}"] = registo
                n_indexados += 1
        _RAPIDAPI_EVENT_INDEX_READY.add("__ALL__")
        # diagnóstico: quantos dos NOSSOS jogos casaram
        casados = 0
        for m in matches:
            pa = (m.get("player1") or {}).get("name", "")
            pb = (m.get("player2") or {}).get("name", "")
            k = _odds_names_key(pa, pb)
            if k and f"*:{k}" in _RAPIDAPI_EMBEDDED_ODDS:
                casados += 1
        print(f"[info] RapidAPI odds embutidas: {n_indexados} eventos indexados; "
              f"{casados}/{len(matches)} dos nossos jogos casaram.")
        # se algum não casou, mostrar quais (para diagnóstico de nomes)
        for m in matches:
            pa = (m.get("player1") or {}).get("name", "")
            pb = (m.get("player2") or {}).get("name", "")
            k = _odds_names_key(pa, pb)
            if k and f"*:{k}" not in _RAPIDAPI_EMBEDDED_ODDS:
                print(f"[diag] sem odds: {pa} vs {pb} (chave {k})")
        _prepare_rapidapi_event_bridge(matches)
    return

    # (código antigo por tour — já não usado, mantido comentado abaixo)
    tours = {m.get("_tour") for m in matches if m.get("_tour")}
    for tour in tours:
        if tour in _RAPIDAPI_EVENT_INDEX_READY:
            continue

        events = _fetch_extend_upcoming_events(tour)
        matched = 0
        for event in events:
            p1 = event.get("player1") or {}
            p2 = event.get("player2") or {}
            n1, n2 = p1.get("name", ""), p2.get("name", "")
            if not n1 or not n2:
                continue
            # odds embutidas: preferir player.odd; fallback ao bloco odds.k1/k2
            def _odd(pl, kkey, ev):
                o = pl.get("odd")
                if o is None:
                    o = (ev.get("odds") or {}).get(kkey)
                try:
                    o = float(o)
                    return o if o > 1 else None
                except (TypeError, ValueError):
                    return None
            oa = _odd(p1, "k1", event)
            ob = _odd(p2, "k2", event)
            if oa is None or ob is None:
                continue
            # indexar por par de apelidos (tolerante à ordem). Guardamos com
            # prefixo de tour E numa chave global (sem tour), para o match
            # funcionar mesmo que o tour do fallback all-upcoming não bata.
            key = _odds_names_key(n1, n2)
            if key:
                registo = {"n1": n1, "n2": n2, "o1": oa, "o2": ob}
                _RAPIDAPI_EMBEDDED_ODDS[f"{tour}:{key}"] = registo
                _RAPIDAPI_EMBEDDED_ODDS.setdefault(f"*:{key}", registo)
                matched += 1

        _RAPIDAPI_EVENT_INDEX_READY.add(tour)
        n_tour = sum(1 for m in matches if m.get("_tour") == tour)
        print(f"[info] RapidAPI odds embutidas {tour}: {len(_RAPIDAPI_EMBEDDED_ODDS)} eventos indexados ({n_tour} jogos a cobrir).")


def _odds_names_key(n1: str, n2: str):
    """Chave estável por par de apelidos, independente da ordem."""
    def _sn(nome):
        toks = [t for t in str(nome).lower().replace(".", " ").split() if t.isalpha()]
        return toks[-1] if toks else str(nome).lower().strip()
    a, b = _sn(n1), _sn(n2)
    if not a or not b:
        return None
    return "|".join(sorted([a, b]))


def _the_odds_sport_keys_for_match(match: dict) -> list[str]:
    """Devolve apenas a competição The Odds API correspondente ao fixture."""
    tour = str(match.get("_tour") or "").strip().lower()
    tournament = " ".join(str(match.get(key) or "") for key in (
        "tournament_name", "tournament", "name", "tier",
    )).casefold().replace("-", " ")
    tournament = re.sub(r"[^a-z0-9]+", " ", tournament).strip()
    aliases = {
        "cincinnati": ("western southern",),
        "canadian": ("rogers cup", "national bank"),
        "queens club champ": ("queens",),
        "italian": ("rome", "roma"),
        "monte carlo": ("montecarlo",),
        "aus open singles": ("australian open",),
        "us open": ("u s open",),
        # The Odds API usa Japan Open, enquanto o feed de fixtures pode
        # apresentar Tokyo ou o patrocinador Kinoshita.
        "japan open": ("tokyo", "kinoshita"),
        # O feed atual usa "Shanghai Rolex Masters"; a The Odds API usa a
        # chave histórica "Shanghai Masters".
        "shanghai masters": ("shanghai rolex", "rolex shanghai"),
    }
    tournament_tokens = set(tournament.split())
    matches = []
    for sport_key in ODDS_API_TENNIS_SPORT_KEYS:
        prefix = f"tennis_{tour}_"
        if not tour or not sport_key.startswith(prefix):
            continue
        suffix = sport_key.removeprefix(prefix).replace("_", " ")
        # Providers podem inserir um patrocinador no meio do nome, por
        # exemplo "Shanghai Rolex Masters". Exigir todos os tokens próprios
        # da competição preserva a especificidade sem depender da ordem
        # consecutiva da frase.
        suffix_tokens = set(suffix.split())
        if (
            suffix in tournament
            or suffix_tokens.issubset(tournament_tokens)
            or any(alias in tournament for alias in aliases.get(suffix, ()))
        ):
            matches.append(sport_key)
    return matches


def _select_the_odds_sport_keys(matches: list[dict], maximum: int) -> tuple[list[str], list[str]]:
    """Escolhe competições sem deixar um tour sem quote, por cobertura.

    A quota é pequena e uma execução pode conter mais do que um torneio ATP e
    WTA. Reservamos primeiro uma competição por tour e só depois preenchemos
    as vagas restantes. Assim, por exemplo, ATP China + ATP Japão não adiam o
    WTA China apenas por a chave deste último aparecer depois alfabeticamente.
    """
    keys_by_tour: dict[str, dict[str, int]] = {}
    for match in matches:
        tour = str(match.get("_tour") or "").strip().lower()
        if not tour:
            continue
        counts = keys_by_tour.setdefault(tour, {})
        for sport_key in _the_odds_sport_keys_for_match(match):
            counts[sport_key] = counts.get(sport_key, 0) + 1

    first_per_tour: list[str] = []
    remaining: list[tuple[str, int]] = []
    for tour in ("atp", "wta"):
        keys = sorted(keys_by_tour.pop(tour, {}).items(), key=lambda item: (-item[1], item[0]))
        if keys:
            first_per_tour.append(keys[0][0])
            remaining.extend(keys[1:])
    for tour in sorted(keys_by_tour):
        remaining.extend(keys_by_tour[tour].items())

    ordered = first_per_tour + [key for key, _ in sorted(remaining, key=lambda item: (-item[1], item[0]))]
    limit = max(0, int(maximum))
    return ordered[:limit], ordered[limit:]


def prepare_the_odds_market_index(matches: list[dict]) -> None:
    """Carrega uma vez por execução as Moneylines atuais da The Odds API."""
    if not THE_ODDS_API_ENABLED:
        print("[odds] The Odds API desativada por defeito (THE_ODDS_API_ENABLED=0).")
        return
    if not ODDS_API_KEY:
        print("[odds] The Odds API indisponível: ODDS_API_KEY ausente.")
        return
    sport_keys, deferred = _select_the_odds_sport_keys(
        matches, THE_ODDS_API_MAX_COMPETITIONS_PER_RUN
    )
    if not sport_keys:
        print("[odds] The Odds API: nenhum torneio elegível tem chave configurada.")
        return
    if deferred:
        print(
            "[odds] The Odds API: limite de competições por execução atingido; "
            f"adiadas sem pricing operacional: {', '.join(deferred)}."
        )
    for sport_key in sport_keys:
        if sport_key in _THE_ODDS_INDEX_READY:
            continue
        url = f"{ODDS_API_BASE}/sports/{sport_key}/odds"
        try:
            response = requests.get(url, params={
                "apiKey": ODDS_API_KEY,
                "regions": "eu",
                "markets": "h2h",
                "oddsFormat": "decimal",
                "dateFormat": "iso",
            }, timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
            events = response.json() or []
            if not isinstance(events, list):
                events = []
            _THE_ODDS_EVENTS[sport_key] = events
            _THE_ODDS_INDEX_READY.add(sport_key)
            remaining = response.headers.get("x-requests-remaining") if hasattr(response, "headers") else None
            print(f"[odds] The Odds API {sport_key}: {len(events)} evento(s) recebidos; créditos restantes={remaining or 'N/D'}.")
        except (requests.RequestException, ValueError) as exc:
            _THE_ODDS_EVENTS[sport_key] = []
            _THE_ODDS_INDEX_READY.add(sport_key)
            print(f"[aviso] The Odds API indisponível para {sport_key}: {exc}")


def _the_odds_event_for_match(match: dict) -> Optional[dict]:
    player_a = str((match.get("player1") or {}).get("name") or "")
    player_b = str((match.get("player2") or {}).get("name") or "")
    wanted = _event_names_key(player_a, player_b)
    for sport_key in _the_odds_sport_keys_for_match(match):
        for event in _THE_ODDS_EVENTS.get(sport_key, []):
            if not isinstance(event, dict):
                continue
            names = event.get("participants") or event.get("teams") or [event.get("home_team"), event.get("away_team")]
            if len(names) == 2 and all(names) and _event_names_key(str(names[0]), str(names[1])) == wanted:
                return event
    return None


def fetch_the_odds_moneyline_with_provenance(match: dict) -> tuple[Optional[dict], Optional[dict]]:
    """Obtém um par atual e da mesma casa para pricing/PAPER.

    A idade é avaliada no mercado quando disponível (schema atual da API) e
    no bookmaker apenas para compatibilidade com respostas mais antigas.
    """
    if not THE_ODDS_API_ENABLED:
        return None, None
    event = _the_odds_event_for_match(match)
    if not event:
        return None, None
    player_a = str((match.get("player1") or {}).get("name") or "")
    player_b = str((match.get("player2") or {}).get("name") or "")
    wanted = {_normalize_name(player_a): player_a, _normalize_name(player_b): player_b}
    candidates = []
    for bookmaker in event.get("bookmakers") or []:
        if not isinstance(bookmaker, dict):
            continue
        h2h = next((market for market in bookmaker.get("markets") or []
                    if isinstance(market, dict) and market.get("key") == "h2h"), None)
        captured = (h2h or {}).get("last_update") or bookmaker.get("last_update")
        age = _odds_cache_age_seconds(captured)
        if age is None or age > ODDS_API_MAX_AGE_SECONDS:
            continue
        outcome_map = {}
        for outcome in (h2h or {}).get("outcomes") or []:
            try:
                price = float(outcome.get("price"))
            except (AttributeError, TypeError, ValueError):
                continue
            name = wanted.get(_normalize_name(outcome.get("name")))
            if name and price > 1:
                outcome_map[name] = price
        if set(outcome_map) != {player_a, player_b}:
            continue
        overround = (1 / outcome_map[player_a]) + (1 / outcome_map[player_b]) - 1
        candidates.append({
            "age": age,
            "overround": overround,
            "bookmaker": str(bookmaker.get("title") or bookmaker.get("key") or "N/D"),
            "odds": outcome_map,
            "captured": captured,
        })
    if not candidates:
        return None, None

    # Só uma Moneyline bilateral, da mesma casa e com timestamp fresco pode
    # ser operacional. Avaliamos todas as casas frescas para manter a mesma
    # regra de coerência usada nas outras fontes.
    gate = market_integrity.evaluate_moneyline_market([
        {
            "bookmaker": item["bookmaker"],
            "odd_a": item["odds"][player_a],
            "odd_b": item["odds"][player_b],
        }
        for item in candidates
    ])
    selected = gate.get("selected")
    if not isinstance(selected, dict):
        return None, None
    chosen = next(
        (
            item for item in candidates
            if item["bookmaker"] == selected.get("bookmaker")
            and item["odds"][player_a] == selected.get("odd_a")
            and item["odds"][player_b] == selected.get("odd_b")
        ),
        None,
    )
    if not chosen:
        return None, None

    age = chosen["age"]
    bookmaker = chosen["bookmaker"]
    odds = dict(chosen["odds"])
    captured = chosen["captured"]
    captured_at_utc = _odds_capture_timestamp()
    raw_hash = payload_sha256(event)
    integrity = {
        key: gate.get(key)
        for key in (
            "policy_version", "status", "reason_code", "candidate_count",
            "valid_candidate_count", "coherent_bookmaker_count",
            "minimum_operational_bookmakers", "median_devig_probability_a",
            "dispersion_pp", "pricing_basis",
        )
    }
    provenance = {
        "source": "The Odds API / bookmaker market",
        "endpoint": f"{ODDS_API_BASE}/sports/.../odds",
        "event_id": event.get("id"),
        "captured_at_utc": captured_at_utc,
        "capture_kind": "provider_last_update_verified",
        "provider_timestamp": captured,
        "bookmaker": bookmaker,
        "from_cache": False,
        "cache_age_seconds": age,
        "freshness_status": "FRESH",
        "identity_mapping_status": "VERIFIED",
        "raw_payload_sha256": raw_hash,
        "availability_status": "AVAILABLE",
        "unavailable_reason": None,
        "market_integrity": integrity,
        "operational_pricing_eligible": True,
        "market_quotes": [
            {
                "bookmaker": item["bookmaker"],
                "odds": dict(item["odds"]),
                "provider_timestamp": item["captured"],
                "provider_timestamp_status": "AVAILABLE",
                "freshness_status": "FRESH",
                "identity_mapping_status": "VERIFIED",
                "raw_payload_sha256": raw_hash,
                "market_integrity_status": "FRESH_BOOKMAKER_CANDIDATE",
                "operational_pricing_eligible": True,
            }
            for item in candidates
        ],
    }
    provenance.update(market_integrity.operational_contract_metadata(captured_at_utc))
    provenance["operational_pricing_eligible"] = (
        market_integrity.is_operational_pricing_provenance(provenance)
    )
    if not provenance["operational_pricing_eligible"]:
        return None, None
    return odds, provenance


def fetch_rapidapi_embedded_moneyline_with_provenance(match: dict) -> tuple[Optional[dict], Optional[dict]]:
    """Obtém o par observation-only do feed ``upcoming`` nesta execução.

    A indexação do feed usa apelidos para tolerar a variação de formatos das
    fontes. A identidade continua a ser confirmada para observabilidade, mas
    esta fonte não tem bookmaker nem quote timestamp e nunca é operacional.
    """
    player_a = str((match.get("player1") or {}).get("name") or "").strip()
    player_b = str((match.get("player2") or {}).get("name") or "").strip()
    tour = match.get("_tour")
    key = _odds_names_key(player_a, player_b)
    if not key or not player_a or not player_b:
        return None, None
    embedded = _RAPIDAPI_EMBEDDED_ODDS.get(f"{tour}:{key}") if tour else None
    embedded = embedded or _RAPIDAPI_EMBEDDED_ODDS.get(f"*:{key}")
    if not isinstance(embedded, dict):
        return None, None

    # A chave por apelido apenas encontra uma candidata. A autorização para
    # usar a quote requer ambos os jogadores e a sua orientação verificados.
    # IDs do próprio feed, quando existem, prevalecem sobre a grafia: são
    # imunes a abreviações/transliterações e continuam a rejeitar homónimos.
    fixture_a_id = (match.get("player1Id")
                    or (match.get("player1") or {}).get("id"))
    fixture_b_id = (match.get("player2Id")
                    or (match.get("player2") or {}).get("id"))
    provider_a_id = embedded.get("p1_id")
    provider_b_id = embedded.get("p2_id")
    id_orientation = _rapidapi_pair_orientation_by_ids(
        fixture_a_id, fixture_b_id, provider_a_id, provider_b_id,
    )
    ids_are_complete = all(value not in (None, "") for value in (
        fixture_a_id, fixture_b_id, provider_a_id, provider_b_id,
    ))
    name_orientation = _rapidapi_pair_orientation(
        player_a, player_b, embedded.get("n1"), embedded.get("n2"),
    )
    if id_orientation:
        orientation = id_orientation
        identity_mapping_status = "VERIFIED_PROVIDER_PLAYER_IDS"
    elif ids_are_complete:
        # Ambos os lados declararam IDs mas não correspondem: não deixar que
        # um apelido igual converta uma quote de outro encontro em pricing.
        return None, None
    else:
        orientation = name_orientation
        identity_mapping_status = "VERIFIED_PROVIDER_NAMES"
    if not orientation:
        return None, None
    try:
        odd_1 = float(embedded.get("o1"))
        odd_2 = float(embedded.get("o2"))
    except (TypeError, ValueError):
        return None, None
    if odd_1 <= 1 or odd_2 <= 1:
        return None, None

    if orientation == "direct":
        odds = {player_a: odd_1, player_b: odd_2}
    else:
        odds = {player_a: odd_2, player_b: odd_1}
    provenance = {
        "source": "RapidAPI Tennis API / embedded upcoming feed",
        "endpoint": embedded.get("endpoint") or "N/D",
        "event_id": embedded.get("event_id"),
        "captured_at_utc": embedded.get("captured_at_utc"),
        "capture_kind": "feed_observed_at_capture",
        "provider_timestamp": None,
        "bookmaker": None,
        "from_cache": True,
        "cache_age_seconds": _odds_cache_age_seconds(embedded.get("captured_at_utc")),
        "freshness_status": "OBSERVED_AT_CAPTURE_UNVERIFIED_PROVIDER_TIME",
        "identity_mapping_status": identity_mapping_status,
        "raw_payload_sha256": embedded.get("raw_payload_sha256"),
        "provider_side_a": "player1" if orientation == "direct" else "player2",
        "provider_side_b": "player2" if orientation == "direct" else "player1",
        "market_integrity_status": "OBSERVATION_ONLY",
        "market_integrity_reason_codes": ["EMBEDDED_OBSERVATION_ONLY"],
        "operational_pricing_eligible": False,
    }
    print(f"[odds] {player_a} vs {player_b} | RapidAPI upcoming observado | {odds}")
    return odds, provenance


def fetch_rapidapi_upcoming_operational_moneyline_with_provenance(
    match: dict,
) -> tuple[Optional[dict], Optional[dict]]:
    """Obtém a Moneyline pré-live incluída no feed regular RapidAPI.

    O plano PRO expõe a Moneyline pré-jogo no feed ``upcoming``. Esta função
    só a torna operacional quando o próprio registo do feed contém os dois
    jogadores, a orientação validada e um ``eventId``. Não atribui bookmaker
    nem a apresenta como comparação de casas.
    """
    odds, source = fetch_rapidapi_embedded_moneyline_with_provenance(match)
    source = source or {}
    if not odds or not source.get("event_id"):
        return None, None
    identity_status = str(source.get("identity_mapping_status") or "").upper()
    if identity_status not in {"VERIFIED_PROVIDER_PLAYER_IDS", "VERIFIED_PROVIDER_NAMES"}:
        return None, None

    player_a = str((match.get("player1") or {}).get("name") or "").strip()
    player_b = str((match.get("player2") or {}).get("name") or "").strip()
    if not player_a or not player_b or set(odds) != {player_a, player_b}:
        return None, None

    # O feed não atribui bookmaker. A etiqueta identifica a origem sem fingir
    # que é uma casa específica; o relatório mantém essa limitação explícita.
    feed_label = "N/D — RapidAPI pre-match feed"
    gate = market_integrity.evaluate_moneyline_market([{
        # A gate exige uma etiqueta para validar estruturalmente uma quote.
        # Esta nunca é exposta como bookmaker: a provenance abaixo guarda-o
        # como ausente e assinala explicitamente a limitação do fornecedor.
        "bookmaker": feed_label,
        "odd_a": odds.get(player_a),
        "odd_b": odds.get(player_b),
        "provider_timestamp": None,
    }])
    selected = gate.get("selected")
    if not isinstance(selected, dict):
        return None, None

    captured_at_utc = source.get("captured_at_utc") or _odds_capture_timestamp()
    integrity = {
        key: gate.get(key)
        for key in (
            "policy_version", "status", "reason_code", "candidate_count",
            "valid_candidate_count", "coherent_bookmaker_count",
            "minimum_operational_bookmakers", "median_devig_probability_a",
            "dispersion_pp", "pricing_basis",
        )
    }
    integrity["pricing_basis"] = "verified_provider_pre_match_feed"
    # Challenger 125 conserva a via experimental separada: esta fonte permite
    # relatório factual, mas não deve alterar a política de meia-unidade/PAPER
    # desse tier. Nos restantes tiers elegíveis, a resposta foi recebida nesta
    # execução e é a única Moneyline pré-jogo incluída no plano PRO.
    challenger_experiment = str(match.get("tier") or "").strip() == "Challenger 125"
    promoted = dict(source)
    promoted.update({
        "source": "RapidAPI Tennis API / pre-match match-winner feed",
        "capture_kind": "feed_observed_at_capture",
        "provider_timestamp": None,
        "provider_timestamp_status": "not_exposed_by_upcoming_feed",
        "bookmaker": None,
        "from_cache": False,
        "cache_age_seconds": 0,
        "freshness_status": (
            "OBSERVED_AT_CAPTURE_UNVERIFIED_AGE"
            if challenger_experiment else "OBSERVED_AT_CAPTURE"
        ),
        "identity_mapping_status": identity_status,
        "availability_status": "AVAILABLE",
        "unavailable_reason": None,
        "bookmaker_attribution": "NOT_EXPOSED_BY_PROVIDER_FEED",
        "market_integrity": integrity,
        "market_quotes": [{
            "bookmaker": feed_label,
            "odds": {player_a: float(selected["odd_a"]), player_b: float(selected["odd_b"])},
            "provider_timestamp": None,
            "provider_timestamp_status": "not_exposed_by_upcoming_feed",
            "freshness_status": (
                "OBSERVED_AT_CAPTURE_UNVERIFIED_AGE"
                if challenger_experiment else "OBSERVED_AT_CAPTURE"
            ),
            "identity_mapping_status": identity_status,
            "raw_payload_sha256": source.get("raw_payload_sha256"),
            "market_integrity_status": selected.get("integrity_status"),
            "market_integrity_reason_codes": [],
            "operational_pricing_eligible": True,
        }],
        "operational_pricing_eligible": not challenger_experiment,
    })
    lineage = _rapidapi_quote_lineage(match, odds, promoted)
    promoted["quote_lineage"] = lineage
    if lineage.get("operationally_current") is not True:
        promoted.update({
            "freshness_status": "OBSERVED_AT_CAPTURE_UNVERIFIED_AGE",
            "availability_status": "OBSERVATION_ONLY",
            "unavailable_reason": "repeated_unverified_provider_quote",
            "operational_pricing_eligible": False,
        })
        promoted["market_quotes"][0].update({
            "freshness_status": "OBSERVED_AT_CAPTURE_UNVERIFIED_AGE",
            "market_integrity_reason_codes": [
                "REPEATED_UNVERIFIED_PROVIDER_QUOTE"
            ],
            "operational_pricing_eligible": False,
        })
    promoted.update(market_integrity.operational_contract_metadata(captured_at_utc))
    promoted["operational_pricing_eligible"] = (
        market_integrity.is_operational_pricing_provenance(promoted)
    )
    if not promoted["operational_pricing_eligible"]:
        # A quote continua útil como observação SHADOW e para identidade, mas
        # nunca é devolvida como fonte de preço operacional pelo chamador.
        promoted["availability_status"] = "OBSERVATION_ONLY"
        promoted["unavailable_reason"] = (
            promoted.get("unavailable_reason")
            or (
                "challenger_provider_quote_experimental"
                if challenger_experiment else "provider_quote_contract_rejected"
            )
        )
        register_pending_market_check(match, promoted, available=False)
        return dict(odds), promoted
    register_pending_market_check(match, promoted, available=True)
    print(
        f"[odds] {player_a} vs {player_b} | RapidAPI pre-match match-winner "
        f"observado | {odds}"
    )
    return dict(odds), promoted


def record_market_odds_observation(match: dict, odds: Optional[dict], provenance: Optional[dict]) -> Optional[dict]:
    """Guarda apenas a última observação de mercado para exibir movimento.

    Não altera snapshots nem PAPER, que são ex ante e imutáveis. Se a escrita
    falhar, o pricing continua válido; só a comparação visual fica N/D.
    """
    if not odds or not provenance or not provenance.get("bookmaker"):
        return None
    player_a = (match.get("player1") or {}).get("name", "")
    player_b = (match.get("player2") or {}).get("name", "")
    raw_key = str(match.get("id") or _odds_names_key(player_a, player_b) or "")
    safe_key = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw_key).strip("_")
    if not safe_key:
        return None
    try:
        path = _MARKET_OBSERVATION_STORE.entity_path("market_odds", "latest.json")
        previous = _MARKET_OBSERVATION_STORE.get_entry(path, safe_key, max_age_hours=24 * 14)
        current = {
            "odds": dict(odds), "bookmaker": provenance.get("bookmaker"),
            "provider_timestamp": provenance.get("provider_timestamp"),
            "captured_at_utc": provenance.get("captured_at_utc"),
        }
        _MARKET_OBSERVATION_STORE.set_entry(path, safe_key, current)
    except (OSError, TypeError, ValueError):
        return None
    if not isinstance(previous, dict) or previous.get("bookmaker") != current["bookmaker"]:
        return None
    movement = {"previous_captured_at_utc": previous.get("captured_at_utc"), "bookmaker": current["bookmaker"], "players": {}}
    for player, current_odd in odds.items():
        try:
            old = float((previous.get("odds") or {}).get(player))
            new = float(current_odd)
        except (TypeError, ValueError):
            continue
        movement["players"][player] = {"previous": old, "current": new, "delta": round(new - old, 3)}
    return movement if movement["players"] else None


_EVENT_NON_PRELIVE_STATUSES = {
    "live", "in progress", "in_play", "in-play", "suspended", "interrupted",
    "resumed", "completed", "finished", "cancelled", "canceled", "walkover",
}


def _iter_event_dicts(value: object):
    """Percorre respostas variáveis do endpoint ``event/get`` sem assumir schema."""
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _iter_event_dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from _iter_event_dicts(child)


def _event_person_name(value: object) -> str:
    if isinstance(value, dict):
        for key in ("name", "fullName", "playerName", "participantName"):
            if value.get(key):
                return str(value[key]).strip()
    return str(value or "").strip()


def _event_start(value: object) -> Optional[datetime]:
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)) or str(value).strip().isdigit():
            raw = float(value)
            # APIs diferentes usam segundos ou milissegundos Unix.
            if raw > 10_000_000_000:
                raw /= 1000
            return datetime.fromtimestamp(raw, tz=timezone.utc)
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _validated_event_record(
    payload: object,
    match: dict,
    *,
    require_explicit_event_id: bool = False,
) -> Optional[dict]:
    """Extrai só um evento cuja identidade e estado possam ser comprovados.

    ``recent-odds`` não traz participantes. Portanto nunca podemos usar as
    suas odds sem primeiro provar, via ``event/get``, que o eventId é do par
    certo e em que ordem o fornecedor publicou os jogadores.
    """
    expected_a = str((match.get("player1") or {}).get("name") or "").strip()
    expected_b = str((match.get("player2") or {}).get("name") or "").strip()
    try:
        fixture_start = datetime.fromisoformat(str(match.get("date") or "").replace("Z", "+00:00"))
        fixture_start = fixture_start.replace(tzinfo=timezone.utc) if fixture_start.tzinfo is None else fixture_start.astimezone(timezone.utc)
    except (TypeError, ValueError):
        fixture_start = None

    rejected = None
    for node in _iter_event_dicts(payload):
        event_id = node.get("eventId") or node.get("event_id")
        if event_id in (None, "") and not require_explicit_event_id:
            event_id = node.get("id")
        left = node.get("participant1") or node.get("player1") or node.get("home")
        right = node.get("participant2") or node.get("player2") or node.get("away")
        first = _event_person_name(left)
        second = _event_person_name(right)
        if event_id in (None, ""):
            continue
        id_orientation = _event_player_id_orientation(node, match)
        # IDs completos conhecidos têm prioridade absoluta: um conflito de ID
        # não pode ser "corrigido" pela semelhança dos nomes apresentados.
        if id_orientation == "mismatch":
            continue
        orientation = id_orientation
        if not orientation and first and second:
            orientation = _rapidapi_pair_orientation(
                expected_a, expected_b, first, second,
            )
        if not orientation:
            continue
        status = next((node.get(key) for key in ("status", "state", "matchStatus", "match_status") if node.get(key) is not None), None)
        if status is not None and str(status).strip().casefold() in _EVENT_NON_PRELIVE_STATUSES:
            rejected = {"valid": False, "reason": "event_not_prelive", "event_id": str(event_id), "event_status": str(status)}
            continue
        if node.get("live") not in (None, False, 0, "0", "false", "False", ""):
            rejected = {"valid": False, "reason": "event_not_prelive", "event_id": str(event_id), "event_status": "live"}
            continue
        event_start = _event_start(next((node.get(key) for key in ("startTimestamp", "start_time", "startTime", "date", "commence_time") if node.get(key) is not None), None))
        # Uma hora agendada já ultrapassada não é prova de início: o jogo
        # pode estar atrasado. Só estado/live/score autoriza exclusão.
        if fixture_start and event_start and abs((event_start - fixture_start).total_seconds()) > 36 * 3600:
            rejected = {"valid": False, "reason": "event_time_mismatch", "event_id": str(event_id), "event_start": event_start.isoformat()}
            continue
        return {
            "valid": True, "event_id": str(event_id),
            "participant1": expected_a if orientation == "direct" else expected_b,
            "participant2": expected_b if orientation == "direct" else expected_a,
            "event_status": str(status or "scheduled"),
            "event_start": event_start.isoformat() if event_start else None,
            "identity_source": (
                "verified_player_ids" if id_orientation else "verified_exact_names"
            ),
            "event_identity_validation_basis": (
                "PLAYER_IDS" if id_orientation else "EXACT_NAMES"
            ),
        }
    return rejected


def _validated_event_record_by_match_id(
    payload: object,
    match: dict,
    *,
    require_explicit_event_id: bool = False,
) -> Optional[dict]:
    """Valida um evento pré-live pelo matchId, mantendo a ordem das odds.

    É um fallback estrito para o feed Extend: útil apenas quando os nomes
    exibidos pelo fornecedor são abreviados. A igualdade do matchId inclui os
    IDs dos dois jogadores, torneio e (quando fornecido) ronda.
    """
    expected_a = str((match.get("player1") or {}).get("name") or "").strip()
    expected_b = str((match.get("player2") or {}).get("name") or "").strip()
    fixture_start = _fixture_start_utc(match)
    rejected = None
    for node in _iter_event_dicts(payload):
        orientation = _event_match_id_orientation(node, match)
        if not orientation:
            continue
        event_id = node.get("eventId") or node.get("event_id")
        if event_id in (None, "") and not require_explicit_event_id:
            event_id = node.get("id")
        if event_id in (None, ""):
            continue
        status = next((node.get(key) for key in ("status", "state", "matchStatus", "match_status") if node.get(key) is not None), None)
        if status is not None and str(status).strip().casefold() in _EVENT_NON_PRELIVE_STATUSES:
            rejected = {"valid": False, "reason": "event_not_prelive", "event_id": str(event_id), "event_status": str(status)}
            continue
        if node.get("live") not in (None, False, 0, "0", "false", "False", ""):
            rejected = {"valid": False, "reason": "event_not_prelive", "event_id": str(event_id), "event_status": "live"}
            continue
        event_start = _event_start(next((node.get(key) for key in ("startTimestamp", "start_time", "startTime", "date", "commence_time") if node.get(key) is not None), None))
        if fixture_start and event_start and abs((event_start - fixture_start).total_seconds()) > 36 * 3600:
            rejected = {"valid": False, "reason": "event_time_mismatch", "event_id": str(event_id), "event_start": event_start.isoformat()}
            continue
        first, second = (expected_a, expected_b) if orientation == "direct" else (expected_b, expected_a)
        return {
            "valid": True, "event_id": str(event_id),
            "participant1": expected_a if orientation == "direct" else expected_b,
            "participant2": expected_b if orientation == "direct" else expected_a,
            "event_status": str(status or "scheduled"),
            "event_start": event_start.isoformat() if event_start else None,
            "identity_source": "verified_match_id",
            # `_event_match_id_orientation` accepts only the deterministic
            # provider matchId composed from both player IDs, tournament and,
            # when present, round. This is structural, not textual, evidence.
            "event_identity_validation_basis": "STRUCTURAL_MATCH_ID",
        }
    return rejected


def rapidapi_event_integrity(match: dict) -> dict:
    """Valida a identidade/pre-live do evento de mercado sem bloquear sem dados.

    ``unknown`` não exclui um fixture: o relatório factual pode continuar sem
    preço. ``rejected`` é uma prova factual de evento errado/já iniciado e é
    excluído antes de qualquer enriquecimento, relatório ou PAPER.
    """
    record = _rapidapi_event_record_for_match(match)
    if record and record.get("valid"):
        return {"status": "verified", **record}
    if record and record.get("valid") is False:
        return {"status": "rejected", **record}
    return {"status": "unknown", "reason": "event_identity_unavailable"}


def _event_diagnostic_key(match: dict) -> str:
    player_a = str((match.get("player1") or {}).get("name") or "").strip()
    player_b = str((match.get("player2") or {}).get("name") or "").strip()
    return str(match.get("id") or f"{player_a}|{player_b}|{str(match.get('date') or '')[:10]}")


def _record_event_identity_diagnostic(match: dict, **values) -> None:
    key = _event_diagnostic_key(match)
    player_a = str((match.get("player1") or {}).get("name") or "").strip()
    player_b = str((match.get("player2") or {}).get("name") or "").strip()
    current = _RAPIDAPI_EVENT_LOOKUP_DIAGNOSTICS.setdefault(key, {
        "match_key": key,
        "tour": str(match.get("_tour") or "unknown").casefold(),
        "players": [player_a, player_b],
        "lookup_attempts": 0,
        "identity_api_calls": 0,
    })
    current.update({name: value for name, value in values.items() if value is not None})


def _rapidapi_fallback_name_variants(name: object) -> list[tuple[str, str]]:
    """Variantes completas auditadas; nunca iniciais geradas combinatoriamente."""
    value = str(name or "").strip()
    if not value:
        return []
    normalized = _normalize_name(value)
    aliases = {
        "cori gauff": "Coco Gauff",
        "coco gauff": "Cori Gauff",
    }
    result = [(value, "fixture_exact")]
    if normalized in aliases:
        result.append((aliases[normalized], "audited_alias"))
    return result


def _rapidapi_event_fallback_attempts(
    player_a: str, player_b: str, start: datetime,
) -> list[tuple[str, str, str, str]]:
    """Plano pequeno, ordenado e determinístico para ``event/get``."""
    a_variants = _rapidapi_fallback_name_variants(player_a)
    b_variants = _rapidapi_fallback_name_variants(player_b)
    if not a_variants or not b_variants:
        return []
    base_date = start.date().isoformat()
    candidates: list[tuple[str, str, str, str]] = [
        (a_variants[0][0], b_variants[0][0], base_date, "fixture_exact_direct"),
        (b_variants[0][0], a_variants[0][0], base_date, "fixture_exact_reverse"),
    ]
    alias_a = a_variants[-1][0]
    alias_b = b_variants[-1][0]
    if (alias_a, alias_b) != (a_variants[0][0], b_variants[0][0]):
        candidates.extend((
            (alias_a, alias_b, base_date, "audited_alias_direct"),
            (alias_b, alias_a, base_date, "audited_alias_reverse"),
        ))
    for offset in (-1, 1):
        date_only = (start + timedelta(days=offset)).date().isoformat()
        candidates.extend((
            (a_variants[0][0], b_variants[0][0], date_only, f"fixture_date_{offset:+d}_direct"),
            (b_variants[0][0], a_variants[0][0], date_only, f"fixture_date_{offset:+d}_reverse"),
        ))
    return list(dict.fromkeys(candidates))[:RAPIDAPI_EVENT_FALLBACK_MAX_ATTEMPTS]


def _rapidapi_event_record_for_match(match: dict) -> Optional[dict]:
    """Resolve o identificador Extend usado pelos endpoints de odds.

    Os fixtures do pipeline e a API de odds usam identificadores diferentes.
    O índice antigo cobre os casos em que a API já devolve essa ponte; caso
    contrário, resolve por jogadores e data do próprio fixture, como o
    monitor SHADOW validado em produção.
    """
    tour = match.get("_tour")
    p1 = match.get("player1") or {}
    p2 = match.get("player2") or {}
    pid1 = match.get("player1Id", p1.get("id"))
    pid2 = match.get("player2Id", p2.get("id"))
    tid = match.get("tournamentId") or match.get("tournament_id")
    rid = match.get("roundId") or match.get("round_id")

    index_keys = []
    if match.get("id") not in (None, ""):
        index_keys.append(f"{tour}:fixture:{match['id']}")
    for key in (
        _event_match_key(pid1, pid2, tid, rid),
        _event_match_key(pid2, pid1, tid, rid),
        _event_match_key(pid1, pid2, tid),
        _event_match_key(pid2, pid1, tid),
    ):
        if key:
            index_keys.append(f"{tour}:{key}")
    for index_key in index_keys:
        indexed = _RAPIDAPI_EVENT_INDEX.get(index_key)
        if isinstance(indexed, dict) and indexed.get("valid"):
            # O registo foi validado contra esta fixture no mesmo run; a
            # ordem dos participantes permite mapear od1/od2 sem inferência.
            _record_event_identity_diagnostic(
                match,
                availability_status="VERIFIED",
                identity_source=(
                    f"{indexed.get('identity_index_source')}:{indexed.get('identity_source')}"
                    if indexed.get("identity_index_source") else
                    indexed.get("identity_source") or "verified_run_index"
                ),
                resolution_path="index",
                index_source=indexed.get("identity_index_source") or "verified_run_index",
                event_identity_validation_basis=indexed.get(
                    "event_identity_validation_basis"
                ),
                cache_status="NOT_APPLICABLE",
                unavailable_reason=None,
            )
            return dict(indexed)

    player_a = str((match.get("player1") or {}).get("name") or "").strip()
    player_b = str((match.get("player2") or {}).get("name") or "").strip()
    try:
        start = datetime.fromisoformat(str(match.get("date") or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if not player_a or not player_b:
        return None

    cache_key = _event_diagnostic_key(match)
    if cache_key in _RAPIDAPI_EVENT_LOOKUP_CACHE:
        cached = _RAPIDAPI_EVENT_LOOKUP_CACHE[cache_key]
        if cache_key not in _RAPIDAPI_EVENT_LOOKUP_DIAGNOSTICS:
            _record_event_identity_diagnostic(
                match,
                availability_status="VERIFIED" if cached and cached.get("valid") else "UNAVAILABLE",
                identity_source="in_run_cache",
                resolution_path="in_run_cache",
                cache_status="HIT",
                event_identity_validation_basis=(cached or {}).get(
                    "event_identity_validation_basis"
                ),
                unavailable_reason=(cached or {}).get("reason") if cached else "event_identity_unavailable",
            )
        return cached

    persisted = _cached_event_record_for_match(match)
    if persisted:
        _RAPIDAPI_EVENT_LOOKUP_CACHE[cache_key] = persisted
        _record_event_identity_diagnostic(
            match,
            availability_status="VERIFIED" if persisted.get("valid") else "REJECTED",
            unavailable_reason=persisted.get("reason"),
            identity_source=persisted.get("identity_cache"),
            resolution_path="persistent_cache",
            cache_status="HIT",
            event_identity_validation_basis=persisted.get(
                "event_identity_validation_basis"
            ),
        )
        return persisted

    attempts = _rapidapi_event_fallback_attempts(player_a, player_b, start)
    _record_event_identity_diagnostic(
        match, cache_status="MISS", resolution_path="fallback_after_miss",
    )
    last_failure = "event_identity_unavailable"
    rejected_record: Optional[dict] = None
    attempted_methods: list[str] = []
    calls_before = get_rapidapi_call_count()
    for left, right, date_only, method in attempts:
        attempted_methods.append(method)
        url = f"{RAPIDAPI_EXTEND_BASE}/event/get/{quote(left, safe='')}/{quote(right, safe='')}/{date_only}"
        try:
            response = _rapidapi_get(url)
            if response.status_code != 200:
                last_failure = f"event_lookup_http_{response.status_code}"
                continue
            record = _validated_event_record(response.json() or {}, match)
            if record:
                if not record.get("valid"):
                    rejected_record = record
                    last_failure = str(record.get("reason") or "event_not_prelive")
                    continue
                record = dict(record)
                record["identity_source"] = f"bounded_event_get:{method}"
                _record_event_identity_diagnostic(
                    match,
                    availability_status="VERIFIED",
                    identity_source=record["identity_source"],
                    event_identity_validation_basis=record.get(
                        "event_identity_validation_basis"
                    ),
                    lookup_attempts=len(attempted_methods),
                    identity_api_calls=get_rapidapi_call_count() - calls_before,
                    attempted_methods=list(attempted_methods),
                )
                _RAPIDAPI_EVENT_LOOKUP_CACHE[cache_key] = record
                _persist_event_record(match, record)
                return record
            last_failure = "event_identity_not_in_response"
        except RapidAPIBudgetExceeded:
            last_failure = "event_lookup_budget_exceeded"
            break
        except (requests.RequestException, ValueError):
            last_failure = "event_lookup_request_failed"
    _RAPIDAPI_EVENT_LOOKUP_CACHE[cache_key] = rejected_record
    _record_event_identity_diagnostic(
        match,
        availability_status="REJECTED" if rejected_record else "UNAVAILABLE",
        unavailable_reason=last_failure,
        identity_source="bounded_event_get",
        lookup_attempts=len(attempted_methods),
        identity_api_calls=get_rapidapi_call_count() - calls_before,
        attempted_methods=list(attempted_methods),
    )
    return rejected_record


def _rapidapi_event_id_for_match(match: dict) -> Optional[str]:
    record = _rapidapi_event_record_for_match(match)
    return str(record["event_id"]) if record and record.get("valid") and record.get("event_id") else None


def fetch_rapidapi_recent_moneyline_with_provenance(match: dict) -> tuple[Optional[dict], Optional[dict]]:
    """Obtém a Moneyline ``recent-odds`` observada agora, por bookmaker.

    A auditoria CHANGE-2026-08-30-010 demonstrou que ``addTime`` pode ficar
    parado enquanto ``od1``/``od2`` continuam a atualizar. A frescura desta
    fonte é, por isso, a hora da resposta diretamente recebida pelo bot; o
    ``addTime`` é preservado como metadado, mas nunca usado para bloquear a
    cotação. A identidade, ordem, casa nomeada, par bilateral e estado
    pré-live do evento continuam a ser obrigatórios. A proveniência declara
    explicitamente que a frescura é a captura direta da resposta, não uma
    confirmação da idade do ``addTime``.
    """
    player_a = str((match.get("player1") or {}).get("name") or "").strip()
    player_b = str((match.get("player2") or {}).get("name") or "").strip()
    event = _rapidapi_event_record_for_match(match)
    event_id = str(event.get("event_id")) if event and event.get("valid") and event.get("event_id") else None
    if not event_id or not player_a or not player_b:
        cache_key = _event_diagnostic_key(match)
        diagnostic = dict(_RAPIDAPI_EVENT_LOOKUP_DIAGNOSTICS.get(cache_key) or {})
        diagnostic.setdefault("availability_status", "UNAVAILABLE")
        diagnostic.setdefault(
            "unavailable_reason",
            str((event or {}).get("reason") or "event_identity_unavailable"),
        )
        diagnostic.update({
            "source": "RapidAPI Tennis API / event lookup",
            "endpoint": "event/get/{participant1}/{participant2}/{date}",
            "event_id": None,
            "bookmaker": None,
            "from_cache": diagnostic.get("cache_status") == "HIT",
            "operational_pricing_eligible": False,
        })
        diagnostic.update(market_integrity.operational_contract_metadata())
        print(
            f"[aviso] odds operacionais indisponíveis para {player_a} vs {player_b}: "
            f"{diagnostic['unavailable_reason']}."
        )
        register_pending_market_check(match, diagnostic, available=False)
        return None, diagnostic
    if event_id in _RAPIDAPI_FRESH_ODDS_CACHE:
        cached = _RAPIDAPI_FRESH_ODDS_CACHE[event_id]
        if not cached:
            return None, None
        provenance = dict(cached["provenance"])
        provenance["from_cache"] = True
        provenance["cache_age_seconds"] = _odds_cache_age_seconds(provenance.get("captured_at_utc"))
        cached_odds = cached.get("odds")
        return dict(cached_odds) if isinstance(cached_odds, dict) else None, provenance

    url = f"{RAPIDAPI_EXTEND_BASE}/event/recent-odds/get/{event_id}"
    try:
        response = _rapidapi_get(url)
        response.raise_for_status()
        response_payload = response.json() or {}
        market = (response_payload.get("result") or {}).get("Full Time Result") or {}
    except (requests.RequestException, ValueError, RapidAPIBudgetExceeded) as exc:
        print(f"[aviso] odds frescas RapidAPI indisponíveis para {player_a} vs {player_b}: {exc}")
        _RAPIDAPI_FRESH_ODDS_CACHE[event_id] = None
        provenance = {
            "source": "RapidAPI Tennis API / recent-odds",
            "endpoint": url,
            "event_id": event_id,
            "event_identity_source": event.get("identity_source"),
            "event_identity_validation_basis": event.get(
                "event_identity_validation_basis"
            ),
            "bookmaker": None,
            "from_cache": False,
            "availability_status": "UNAVAILABLE",
            "unavailable_reason": "recent_odds_request_failed",
            "operational_pricing_eligible": False,
        }
        provenance.update(market_integrity.operational_contract_metadata())
        register_pending_market_check(match, provenance, available=False)
        return None, provenance

    # Normaliza todos os candidatos para a ordem local A/B antes do gate.
    # Assim, a mediana e as probabilidades de-vig auditadas referem-se sempre
    # ao ``player_a`` do snapshot, mesmo quando o provider lista esse jogador
    # como participant2.
    if _normalize_name(event.get("participant1")) == _normalize_name(player_a):
        participant1_is_a = True
    elif _normalize_name(event.get("participant1")) == _normalize_name(player_b):
        participant1_is_a = False
    else:  # defesa adicional: não há mapeamento seguro, logo não há pricing
        _RAPIDAPI_FRESH_ODDS_CACHE[event_id] = None
        provenance = {
            "source": "RapidAPI Tennis API / recent-odds",
            "endpoint": url,
            "event_id": event_id,
            "event_identity_source": event.get("identity_source"),
            "event_identity_validation_basis": event.get(
                "event_identity_validation_basis"
            ),
            "bookmaker": None,
            "from_cache": False,
            "availability_status": "UNAVAILABLE",
            "unavailable_reason": "event_participant_mapping_unavailable",
            "operational_pricing_eligible": False,
        }
        provenance.update(market_integrity.operational_contract_metadata())
        register_pending_market_check(match, provenance, available=False)
        return None, provenance

    candidates = []
    for bookmaker, quote_data in market.items():
        if not isinstance(quote_data, dict):
            continue
        try:
            provider_at = datetime.fromtimestamp(float(quote_data.get("addTime")), tz=timezone.utc)
        except (TypeError, ValueError, OverflowError, OSError):
            provider_at = None
        candidates.append({
            "bookmaker": str(bookmaker),
            "odd_a": quote_data.get("od1") if participant1_is_a else quote_data.get("od2"),
            "odd_b": quote_data.get("od2") if participant1_is_a else quote_data.get("od1"),
            "provider_timestamp": provider_at.isoformat(timespec="seconds") if provider_at else None,
        })

    gate = market_integrity.evaluate_moneyline_market(candidates)
    selected = gate.get("selected")
    captured_at_utc = _odds_capture_timestamp()
    raw_hash = payload_sha256(response_payload)

    def _mapped_quote(item):
        quote_odds = {player_a: item["odd_a"], player_b: item["odd_b"]}
        return {
            "bookmaker": item.get("bookmaker"),
            "odds": quote_odds,
            "provider_timestamp": item.get("provider_timestamp"),
            "provider_timestamp_status": "unreliable_for_freshness",
            "freshness_status": "OBSERVED_AT_CAPTURE",
            "identity_mapping_status": "VERIFIED",
            "event_identity_validation_basis": event.get(
                "event_identity_validation_basis"
            ),
            "provider_side_a": "od1" if participant1_is_a else "od2",
            "provider_side_b": "od2" if participant1_is_a else "od1",
            "raw_payload_sha256": raw_hash,
            "market_integrity_status": item.get("integrity_status"),
            "market_integrity_reason_codes": [item["reason_code"]] if item.get("reason_code") else [],
            "operational_pricing_eligible": bool(item.get("operational_pricing_eligible")),
        }

    market_quotes = [_mapped_quote(item) for item in gate.get("valid_candidates") or []]
    integrity_summary = {
        key: gate.get(key)
        for key in (
            "policy_version", "status", "reason_code", "candidate_count",
            "valid_candidate_count", "coherent_bookmaker_count",
            "minimum_operational_bookmakers", "median_devig_probability_a", "dispersion_pp",
            "pricing_basis",
        )
    }
    integrity_summary["rejected_candidates"] = [
        {key: item.get(key) for key in ("bookmaker", "odd_a", "odd_b", "reason_code")}
        for item in gate.get("rejected_candidates") or []
    ]

    if not isinstance(selected, dict):
        reason = str(gate.get("reason_code") or market_integrity.NO_VALID_MONEYLINE_CANDIDATE)
        print(
            f"[aviso] Moneyline operacional indisponível para {player_a} vs {player_b}: "
            f"{reason}."
        )
        provenance = {
            "source": "RapidAPI Tennis API / recent-odds",
            "endpoint": url,
            "event_id": event_id,
            "event_identity_source": event.get("identity_source"),
            "event_identity_validation_basis": event.get(
                "event_identity_validation_basis"
            ),
            "captured_at_utc": captured_at_utc,
            "capture_kind": "rapidapi_response_observed_at_capture",
            "provider_timestamp": None,
            "provider_timestamp_status": "unreliable_for_freshness",
            "bookmaker": None,
            "from_cache": False,
            "cache_age_seconds": 0,
            "freshness_status": "OBSERVED_AT_CAPTURE",
            "identity_mapping_status": "VERIFIED",
            "raw_payload_sha256": raw_hash,
            "availability_status": "UNAVAILABLE",
            "unavailable_reason": reason,
            "market_integrity": integrity_summary,
            "market_quotes": market_quotes,
            "operational_pricing_eligible": False,
        }
        provenance.update(market_integrity.operational_contract_metadata(captured_at_utc))
        _RAPIDAPI_FRESH_ODDS_CACHE[event_id] = {"odds": None, "provenance": provenance}
        register_pending_market_check(match, provenance, available=False)
        return None, provenance

    bookmaker = str(selected["bookmaker"])
    odd_a, odd_b = float(selected["odd_a"]), float(selected["odd_b"])
    provider_at = selected.get("provider_timestamp")
    odds = {player_a: odd_a, player_b: odd_b}

    provenance = {
        "source": "RapidAPI Tennis API / recent-odds",
        "endpoint": url,
        "event_id": event_id,
        "event_identity_source": event.get("identity_source"),
        "event_identity_validation_basis": event.get(
            "event_identity_validation_basis"
        ),
        "captured_at_utc": captured_at_utc,
        "capture_kind": "rapidapi_response_observed_at_capture",
        "provider_timestamp": provider_at,
        "provider_timestamp_status": "unreliable_for_freshness",
        "bookmaker": bookmaker,
        "from_cache": False,
        "cache_age_seconds": 0,
        "freshness_status": "OBSERVED_AT_CAPTURE",
        "identity_mapping_status": "VERIFIED",
        "provider_side_a": "od1" if participant1_is_a else "od2",
        "provider_side_b": "od2" if participant1_is_a else "od1",
        "raw_payload_sha256": raw_hash,
        "availability_status": "AVAILABLE",
        "unavailable_reason": None,
        "market_integrity": integrity_summary,
        "market_quotes": market_quotes,
        "operational_pricing_eligible": selected.get("operational_pricing_eligible") is True,
    }
    provenance.update(market_integrity.operational_contract_metadata(captured_at_utc))
    provenance["operational_pricing_eligible"] = (
        market_integrity.is_operational_pricing_provenance(provenance)
    )
    _RAPIDAPI_FRESH_ODDS_CACHE[event_id] = {"odds": odds, "provenance": provenance}
    register_pending_market_check(match, provenance, available=True)
    print(f"[odds] {player_a} vs {player_b} | RapidAPI recent-odds observado · {bookmaker} | {odds}")
    return odds, provenance


def fetch_rapidapi_moneyline_with_provenance(match: dict) -> tuple[Optional[dict], Optional[dict]]:
    """Path legado non-operational preservado apenas para compatibilidade.

    NÃO usar para pricing/PAPER. Este wrapper pode escolher lados de casas
    diferentes e existe apenas para audit trail de consumidores antigos:
    1) ODDS EMBUTIDAS na lista upcoming (player.odd) — indexadas por apelidos.
       É a fonte principal: não depende de cruzar eventId (que falhava para
       alguns jogos) nem de uma segunda chamada.
    2) Fallback: endpoint recent-odds/get/{eventId}, se o eventId existir.
    Devolve odds e proveniência factual. A hora de captura é sempre a hora
    do pedido/feed original; um cache hit nunca recebe uma hora nova.
    """
    player_a = (match.get("player1") or {}).get("name", "")
    player_b = (match.get("player2") or {}).get("name", "")
    tour = match.get("_tour")

    # --- 1) odds embutidas (fonte principal) ---
    embedded_odds, embedded_provenance = fetch_rapidapi_embedded_moneyline_with_provenance(match)
    if embedded_odds:
        return embedded_odds, embedded_provenance

    # --- 2) fallback: recent-odds por eventId ---
    event_id = _rapidapi_event_id_for_match(match)
    if not event_id:
        return None, None

    if event_id in _RAPIDAPI_ODDS_CACHE:
        cached = _RAPIDAPI_ODDS_CACHE[event_id]
        if not cached:
            return None, None
        provenance = dict(cached["provenance"])
        provenance["from_cache"] = True
        provenance["cache_age_seconds"] = _odds_cache_age_seconds(provenance.get("captured_at_utc"))
        return cached["odds"], provenance

    url = f"{RAPIDAPI_EXTEND_BASE}/event/recent-odds/get/{event_id}"
    try:
        resp = _rapidapi_get(url)
        resp.raise_for_status()
        result = (resp.json() or {}).get("result") or {}
        market = result.get("Full Time Result") or {}
        if not market:
            _RAPIDAPI_ODDS_CACHE[event_id] = None
            return None, None

        best_a = None
        best_b = None
        best_a_bookmaker = None
        best_b_bookmaker = None

        for bookmaker, quote in market.items():
            if not isinstance(quote, dict):
                continue
            try:
                od1 = float(quote.get("od1"))
                od2 = float(quote.get("od2"))
            except (TypeError, ValueError):
                continue
            if od1 > 1 and (best_a is None or od1 > best_a):
                best_a = od1
                best_a_bookmaker = bookmaker
            if od2 > 1 and (best_b is None or od2 > best_b):
                best_b = od2
                best_b_bookmaker = bookmaker

        odds = {}
        if best_a is not None:
            odds[player_a] = best_a
        if best_b is not None:
            odds[player_b] = best_b
        odds = odds or None
        captured_at_utc = _odds_capture_timestamp()
        provenance = {
            "source": "RapidAPI Tennis API / recent-odds",
            "endpoint": url,
            "event_id": event_id,
            "captured_at_utc": captured_at_utc,
            "capture_kind": "current_at_capture",
            "provider_timestamp": None,
            "bookmaker": ({player_a: best_a_bookmaker, player_b: best_b_bookmaker} if odds else None),
            "from_cache": False,
            "cache_age_seconds": 0,
            "freshness_status": "OBSERVED_AT_CAPTURE_UNVERIFIED_AGE",
            "market_integrity_status": "NOT_EVALUATED_LEGACY",
            "market_integrity_reason_codes": ["LEGACY_COMPOSITE_NON_OPERATIONAL"],
            "operational_pricing_eligible": False,
        }
        _RAPIDAPI_ODDS_CACHE[event_id] = {"odds": odds, "provenance": provenance} if odds else None
        if odds:
            print(f"[odds] {player_a} vs {player_b} | RapidAPI event {event_id} | {odds}")
        else:
            print(f"[aviso] RapidAPI sem Moneyline para {player_a} vs {player_b} (event {event_id}).")
        return odds, provenance if odds else None
    except requests.RequestException as exc:
        print(f"[aviso] falha a obter odds RapidAPI para event {event_id}: {exc}")
        _RAPIDAPI_ODDS_CACHE[event_id] = None
        return None, None


def fetch_rapidapi_moneyline(match: dict) -> Optional[dict]:
    """Compatibilidade: devolve apenas as odds à API chamadora legada."""
    odds, _provenance = fetch_rapidapi_moneyline_with_provenance(match)
    return odds


# --------------------------------------------------------------------- #
# 2. Histórico / H2H / forma / piso (TennisMyLife, com fallback Sackmann)
# --------------------------------------------------------------------- #
_HISTORY_CACHE: dict[str, pd.DataFrame] = {}
_HISTORY_CACHE_LOCK = threading.RLock()
# O histórico principal ATP privilegia TennisMyLife porque traz mais contexto
# desportivo. Essa fonte não inclui, porém, as odds históricas necessárias à
# comparação por faixa de Moneyline. Mantemos uma cache independente para essa
# única leitura, em vez de trocar ou misturar o histórico usado pelo motor.
_HISTORICAL_ODDS_HISTORY_CACHE: dict[str, pd.DataFrame] = {}
_TENNISDATA_DOWNLOAD_INDEX: Optional[dict[tuple[str, int], str]] = None
_TENNISDATA_DOWNLOAD_INDEX_LOCK = threading.Lock()
_TENNISDATA_INDEX_URL = "https://www.tennis-data.co.uk/data.php"
_TENNISDATA_SOURCE_FAILURE: Optional[str] = None


def _tennisdata_network_refresh_enabled() -> bool:
    """Autoriza apenas um refresh explicitamente supervisionado.

    O site deixou de aceitar recolha automatizada e devolve 403 aos runners.
    A execução normal é, por isso, cache-only. A flag existe somente para um
    ambiente em que o operador tenha autorização expressa da fonte; nunca é
    ativada implicitamente pelo bot.
    """
    return str(os.getenv("TENNISDATA_NETWORK_REFRESH", "")).strip().casefold() in {
        "1", "true", "yes", "on",
    }


def _tennismylife_history_key(row: pd.Series) -> str:
    """Chave estável para remover duplicados entre o anual e ``ongoing``."""
    scope = str(row.get("_history_competition_scope") or "unknown")
    tourney_id = row.get("tourney_id")
    match_num = row.get("match_num")
    if pd.notna(tourney_id) and pd.notna(match_num):
        return f"id:{scope}:{tourney_id}:{match_num}"
    parts = (
        row.get("tourney_date"), row.get("tourney_name"),
        row.get("winner_name"), row.get("loser_name"), row.get("score"),
    )
    return f"fallback:{scope}:" + "|".join(
        _normalize_name(str(value)) if pd.notna(value) else ""
        for value in parts
    )


def _deduplicate_tennismylife_history(history: pd.DataFrame) -> pd.DataFrame:
    """Mantém a versão mais completa/recente de cada partida histórica."""
    if history.empty:
        return history
    result = history.copy()
    result["_history_completeness"] = result.notna().sum(axis=1)
    result["_history_dedupe_key"] = result.apply(
        _tennismylife_history_key, axis=1
    )
    # ``ongoing`` é carregado por último. Em igualdade de completude fica a
    # versão mais recente; se a anual tiver mais campos preenchidos, prevalece.
    result["_history_order"] = range(len(result))
    result = result.sort_values(
        ["_history_dedupe_key", "_history_completeness", "_history_order"]
    ).drop_duplicates("_history_dedupe_key", keep="last")
    return result.drop(
        columns=["_history_completeness", "_history_dedupe_key", "_history_order"]
    ).reset_index(drop=True)


def _load_tennismylife(
    tour: str, *, include_challenger: bool = False,
) -> Optional[pd.DataFrame]:
    """
    A TennisMyLife publica ATP e WTA com o mesmo esquema rico de estatísticas.
    Os jogos ATP vêm em ``2026.csv`` e os WTA em ``2026_wta.csv``.

    Carrega os últimos HISTORY_YEARS_TO_LOAD anos e junta tudo num único
    DataFrame, para o H2H cobrir a carreira inteira de um jogador, não só
    o ano corrente. Cada ano em falta é ignorado com aviso — não impede
    os restantes de carregar.

    Para o ATP principal carrega ``{ano}.csv``; para WTA, ``{ano}_wta.csv``.
    Acrescenta o ficheiro ongoing do circuito para que rondas concluídas do
    torneio atual já estejam disponíveis na análise seguinte. Quando
    ``include_challenger`` é verdadeiro, acrescenta ``{ano}_challenger.csv``
    e ``challenger_ongoing_tourneys.csv``. Cada linha fica identificada pela
    origem, para impedir que o universo Challenger contamine silenciosamente
    análises do circuito principal. Qualifying e bases agregadas continuam
    excluídos.
    """
    if tour not in {"atp", "wta"}:
        return None
    include_challenger = bool(include_challenger and tour == "atp")

    cache_root_value = os.getenv("TENNISMYLIFE_CACHE_DIR", "").strip()
    cache_root = Path(cache_root_value) if cache_root_value else None

    def cache_path(name: str) -> Optional[Path]:
        if cache_root is None or Path(name).name != name:
            return None
        return cache_root / f"{name}.gz"

    def validate_frame(frame: pd.DataFrame) -> None:
        if frame.empty or not {
            "winner_name", "loser_name"
        }.issubset(frame.columns):
            raise ValueError("ficheiro sem linhas/colunas de partidas")

    def write_last_known_good(name: str, frame: pd.DataFrame) -> None:
        target = cache_path(name)
        if target is None:
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary_name = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", prefix=f".{target.name}.", suffix=".tmp",
                dir=target.parent, delete=False,
            ) as temporary:
                temporary_name = temporary.name
            frame.to_csv(
                temporary_name, index=False,
                compression={"method": "gzip", "mtime": 0},
            )
            # Não substituir uma cópia boa por bytes truncados ou por uma
            # resposta que deixou de ter o contrato mínimo de partidas.
            validate_frame(pd.read_csv(temporary_name, compression="gzip"))
            os.replace(temporary_name, target)
            temporary_name = None
        finally:
            if temporary_name:
                Path(temporary_name).unlink(missing_ok=True)

    def read_last_known_good(name: str) -> Optional[pd.DataFrame]:
        target = cache_path(name)
        if target is None or not target.exists():
            return None
        try:
            cached = pd.read_csv(target, compression="gzip")
            validate_frame(cached)
            return cached
        except Exception as exc:
            print(f"[aviso] cache TennisMyLife inválida para {name}: {exc}")
            return None

    listing_available = False
    try:
        resp = requests.get(TENNISMYLIFE_FILES_ENDPOINT, headers=_BROWSER_HEADERS, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        files = resp.json().get("files", [])
        by_name = {f.get("name"): f for f in files}
        listing_available = True
    except Exception as exc:
        print(f"[aviso] TennisMyLife (listagem de ficheiros) indisponível: {exc}")
        by_name = {}

    current_year = datetime.now(timezone.utc).year
    frames = []
    remote_files = 0
    cached_files = 0

    def load_file(name: str, scope: str) -> bool:
        nonlocal remote_files, cached_files
        metadata = by_name.get(name)
        if metadata and metadata.get("url"):
            for attempt in (1, 2):
                try:
                    csv_resp = requests.get(
                        metadata["url"], headers=_BROWSER_HEADERS,
                        timeout=REQUEST_TIMEOUT,
                    )
                    csv_resp.raise_for_status()
                    raw_frame = pd.read_csv(io.StringIO(csv_resp.text))
                    validate_frame(raw_frame)
                    write_last_known_good(name, raw_frame)
                    frame = raw_frame.copy()
                    frame["_history_competition_scope"] = scope
                    frame["_history_source_file"] = name
                    frames.append(frame)
                    remote_files += 1
                    return True
                except Exception as exc:
                    print(
                        f"[aviso] falha a carregar TennisMyLife {name}, "
                        f"tentativa {attempt}: {exc}"
                    )

        cached = read_last_known_good(name)
        if cached is not None:
            cached["_history_competition_scope"] = scope
            cached["_history_source_file"] = name
            frames.append(cached)
            cached_files += 1
            print(f"[info] TennisMyLife {name}: última cópia válida utilizada.")
            return True
        return False

    main_years = 0
    challenger_years = 0
    missing_current_main = missing_current_challenger = False
    for offset in range(HISTORY_YEARS_TO_LOAD):
        year = current_year - offset
        name = f"{year}.csv" if tour == "atp" else f"{year}_wta.csv"
        if listing_available and name not in by_name:
            print(f"[aviso] TennisMyLife não tem ficheiro para o ano {year} — a saltar.")
        if load_file(name, "main"):
            main_years += 1
        elif offset == 0:
            missing_current_main = True

        if include_challenger:
            challenger_name = f"{year}_challenger.csv"
            if load_file(challenger_name, "challenger"):
                challenger_years += 1
            elif offset == 0:
                missing_current_challenger = True

    # A season may start in ongoing before the annual archive exists.
    # Keep one more complete year only for the affected circuit.
    prior_year = current_year - HISTORY_YEARS_TO_LOAD
    if missing_current_main:
        prior_file = f"{prior_year}.csv" if tour == "atp" else f"{prior_year}_wta.csv"
        main_years += int(load_file(prior_file, "main"))
    if missing_current_challenger:
        challenger_years += int(load_file(f"{prior_year}_challenger.csv", "challenger"))

    ongoing_files = (
        [
            ("ongoing_tourneys.csv", "main"),
            ("challenger_ongoing_tourneys.csv", "challenger"),
        ]
        if include_challenger
        else [
            (
                "ongoing_tourneys.csv"
                if tour == "atp"
                else "wta_ongoing_tourneys.csv",
                "main",
            )
        ]
    )
    ongoing_loaded = [
        name for name, file_scope in ongoing_files
        if load_file(name, file_scope)
    ]

    if not frames:
        return None

    combined = _deduplicate_tennismylife_history(
        pd.concat(frames, ignore_index=True, sort=False)
    )
    combined.attrs["history_scope"] = (
        "ATP_MAIN_PLUS_CHALLENGER" if include_challenger
        else f"{tour.upper()}_MAIN"
    )
    combined.attrs["history_provider_remote_files"] = remote_files
    combined.attrs["history_provider_cached_files"] = cached_files
    combined.attrs["history_provider_degraded"] = bool(cached_files)
    combined.attrs["history_source"] = "tennismylife"
    print(
        f"[info] TennisMyLife: {tour.upper()} principal {main_years}/"
        f"{HISTORY_YEARS_TO_LOAD} anos; Challenger {challenger_years}/"
        f"{HISTORY_YEARS_TO_LOAD} anos; ongoing "
        f"{', '.join(ongoing_loaded) if ongoing_loaded else 'não'}; "
        f"{len(combined)} jogos únicos; ficheiros remotos {remote_files}; "
        f"últimas cópias válidas {cached_files}."
    )
    return combined


def _load_sackmann(tour: str, year: int) -> Optional[pd.DataFrame]:
    """
    Fallback: ficheiro anual do repositório de Jeff Sackmann. Tenta o ano
    pedido e, se ainda não existir (ex: o ficheiro do ano corrente só é
    publicado a meio da época), tenta o ano anterior automaticamente.
    """
    base = SACKMANN_RAW_BASE if tour == "atp" else SACKMANN_RAW_BASE_WTA
    for candidate_year in (year, year - 1):
        url = f"{base}/{tour}_matches_{candidate_year}.csv"
        try:
            resp = requests.get(url, headers=_BROWSER_HEADERS, timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
            print(f"[info] Sackmann {tour} carregado do ano {candidate_year}.")
            return pd.read_csv(io.StringIO(resp.text))
        except requests.RequestException as exc:
            print(f"[aviso] Sackmann indisponível para {tour} {candidate_year}: {exc}")
            continue
    return None


def _normalize_tennisdata_couk(df: pd.DataFrame) -> pd.DataFrame:
    """
    O tennis-data.co.uk usa nomes de colunas diferentes da TennisMyLife/
    Sackmann (ex: 'Winner' em vez de 'winner_name', 'Date' como datetime
    em vez de 'tourney_date' no formato YYYYMMDD). Sem esta normalização,
    todas as funções de compute_* (que procuram 'winner_name' etc.)
    devolvem None silenciosamente, mesmo com dados válidos carregados —
    confirmado na prática (27/07/2026) com o fallback WTA.

    Nota: colunas que o tennis-data.co.uk não tem (score combinado,
    w_ace/w_df/etc.) continuam None depois desta normalização — isso é
    uma limitação real da fonte, não um bug (compute_serve_return_stats,
    compute_injury_signal e compute_set1_comeback_stats precisam dessas
    colunas e vão continuar a devolver None para dados desta fonte).
    """
    df = df.rename(columns={
        "Winner": "winner_name",
        "Loser": "loser_name",
        "Surface": "surface",
        "WRank": "winner_rank",
        "LRank": "loser_rank",
        "WPts": "winner_rank_points",
        "LPts": "loser_rank_points",
        "Best of": "best_of",
        "Round": "round",
    })
    if "Date" in df.columns:
        df["tourney_date"] = pd.to_datetime(df["Date"], errors="coerce").dt.strftime("%Y%m%d")
    return df


def _discover_tennisdata_couk_downloads() -> dict[tuple[str, int], str]:
    """Descobre os downloads anuais publicados na página oficial.

    O fornecedor deixou de servir de forma estável os antigos caminhos diretos
    ``/{ano}/{ano}.xlsx`` e passou a publicar caminhos versionados na página de
    dados. Descobrir os ``href`` oficiais evita fixar o token atual no código e
    mantém ATP e WTA sob o mesmo contrato.
    """
    global _TENNISDATA_DOWNLOAD_INDEX, _TENNISDATA_SOURCE_FAILURE
    with _TENNISDATA_DOWNLOAD_INDEX_LOCK:
        if _TENNISDATA_DOWNLOAD_INDEX is not None:
            return _TENNISDATA_DOWNLOAD_INDEX
        if _TENNISDATA_SOURCE_FAILURE is not None:
            raise RuntimeError(_TENNISDATA_SOURCE_FAILURE)

        try:
            resp = requests.get(
                _TENNISDATA_INDEX_URL,
                headers=_BROWSER_HEADERS,
                timeout=REQUEST_TIMEOUT,
            )
            resp.raise_for_status()
        except requests.RequestException as exc:
            # A listagem é comum a todos os anos/tours. Repetir o mesmo
            # pedido dezenas de vezes na mesma run não recupera dados e torna
            # o log ruidoso. A execução seguinte volta a tentar normalmente.
            _TENNISDATA_SOURCE_FAILURE = (
                f"listagem oficial indisponivel nesta execucao: {exc}"
            )
            raise RuntimeError(_TENNISDATA_SOURCE_FAILURE) from exc
        index: dict[tuple[str, int], str] = {}
        hrefs = re.findall(
            r"href\s*=\s*['\"]([^'\"]+\.xlsx(?:\?[^'\"]*)?)['\"]",
            resp.text,
            flags=re.IGNORECASE,
        )
        for href in hrefs:
            path = urlparse(href).path.rstrip("/")
            match = re.search(r"/(\d{4})(w?)/(\d{4})\.xlsx$", path, re.IGNORECASE)
            if not match or match.group(1) != match.group(3):
                continue
            year = int(match.group(1))
            tour = "wta" if match.group(2).lower() == "w" else "atp"
            index[(tour, year)] = urljoin(_TENNISDATA_INDEX_URL, href)

        if not index:
            raise ValueError("página oficial sem links anuais ATP/WTA reconhecíveis")
        _TENNISDATA_DOWNLOAD_INDEX = index
        return index


def _tennisdata_couk_download_url(tour: str, year: int) -> str:
    normalized_tour = str(tour).strip().lower()
    if normalized_tour not in {"atp", "wta"}:
        raise ValueError(f"tour tennis-data inválido: {tour!r}")
    index = _discover_tennisdata_couk_downloads()
    url = index.get((normalized_tour, int(year)))
    if not url:
        raise LookupError(
            f"download tennis-data não publicado para {normalized_tour} {year}"
        )
    return url


def _load_tennisdata_couk(tour: str, year: int) -> Optional[pd.DataFrame]:
    """
    Terceira fonte de cruzamento: ficheiro Excel (não CSV!) anual com
    resultados + odds + piso. Formato real confirmado (27/07/2026): o
    ATP fica em "{year}/{year}.xlsx" e o WTA em "{year}w/{year}.xlsx" —
    nada de "atp.csv"/"wta.csv" (isso era um palpite errado anterior).
    """
    try:
        url = _tennisdata_couk_download_url(tour, year)
        headers = {**_BROWSER_HEADERS, "Referer": _TENNISDATA_INDEX_URL}
        resp = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        df = pd.read_excel(io.BytesIO(resp.content))
        return _normalize_tennisdata_couk(df)
    except Exception as exc:
        print(f"[aviso] tennis-data.co.uk indisponível para {tour} {year}: {exc}")
        return None


def _load_tennisdata_couk_multi_year(tour: str, years_to_load: int) -> Optional[pd.DataFrame]:
    """
    Carrega vários anos do tennis-data.co.uk e junta-os. É a rede FIÁVEL
    para o WTA quando o Sackmann está indisponível (30/07/2026): o
    tennis-data.co.uk é estável e tem histórico de vários anos, ao
    contrário do repositório do Sackmann que anda com 404 intermitente.
    Grava também uma cópia local de cada ano em data/history_cache/ para
    reduzir dependência de rede em execuções futuras.
    """
    current_year = datetime.now(timezone.utc).year
    frames = []
    cache_dir = os.path.join("data", "history_cache")
    loaded_years = 0

    for offset in range(years_to_load):
        year = current_year - offset
        local_path = os.path.join(cache_dir, f"{tour}_tdcouk_{year}.csv")
        df_year = None

        # Anos fechados são imutáveis para esta leitura: usar primeiro a
        # cópia persistida evita rede desnecessária. O ano corrente tenta um
        # refresh e cai para a última cópia boa se o fornecedor bloquear o
        # runner.
        if offset > 0 and os.path.exists(local_path):
            try:
                df_year = pd.read_csv(local_path)
            except Exception:
                df_year = None

        # A produção é cache-only. Um refresh de rede só é permitido quando o
        # operador o ativa explicitamente num ambiente autorizado. Depois do
        # primeiro erro, o circuit breaker continua a impedir repetições.
        if (
            df_year is None
            and _tennisdata_network_refresh_enabled()
            and _TENNISDATA_SOURCE_FAILURE is None
        ):
            df_year = _load_tennisdata_couk(tour, year)
            if df_year is not None and not df_year.empty:
                try:
                    os.makedirs(cache_dir, exist_ok=True)
                    df_year.to_csv(local_path, index=False)
                except Exception:
                    pass

        if df_year is None and os.path.exists(local_path):
            try:
                df_year = pd.read_csv(local_path)
            except Exception:
                df_year = None

        if df_year is not None and not df_year.empty:
            frames.append(df_year)
            loaded_years += 1

    if not frames:
        print(
            f"[info] histórico externo de odds {tour}: cache local ausente; "
            "o relatório mantém o histórico canónico do Fenzobot."
        )
        return None

    combined = pd.concat(frames, ignore_index=True)
    print(
        f"[info] cache histórica local {tour}: "
        f"{loaded_years}/{years_to_load} anos, {len(combined)} jogos."
    )
    return combined


def _load_sackmann_multi_year(tour: str, years_to_load: int) -> Optional[pd.DataFrame]:
    """
    Carrega os últimos `years_to_load` anos de jogos do Sackmann e junta
    tudo. Para cada ano, tenta as várias fontes por ordem (raw.github,
    jsDelivr) e usa a primeira que responder — assim não dependemos de
    saber qual espelho está a funcionar hoje. Reativado (28/07/2026)
    depois de o repositório tennis_wta voltar; tornado multi-fonte
    (29/07/2026) depois de o raw dar 404 intermitente nos runners.
    """
    sources = SACKMANN_SOURCES_ATP if tour == "atp" else SACKMANN_SOURCES_WTA
    current_year = datetime.now(timezone.utc).year
    frames = []
    source_hits = {src: 0 for src in sources}

    for offset in range(years_to_load):
        year = current_year - offset
        loaded = False
        for base in sources:
            if loaded:
                break
            url = f"{base}/{tour}_matches_{year}.csv"
            try:
                resp = requests.get(url, headers=_BROWSER_HEADERS, timeout=REQUEST_TIMEOUT)
                resp.raise_for_status()
                df_year = pd.read_csv(io.StringIO(resp.text))
                frames.append(df_year)
                source_hits[base] += 1
                loaded = True
            except Exception:
                continue  # tenta a próxima fonte para este ano
        if not loaded:
            print(f"[aviso] Sackmann {tour}_matches_{year}.csv: falhou em todas as fontes.")

    if not frames:
        return None

    combined = pd.concat(frames, ignore_index=True)
    fontes_usadas = ", ".join(f"{src.split('//')[1].split('/')[0]}={n}" for src, n in source_hits.items() if n > 0)
    print(f"[info] Sackmann {tour}: {len(frames)}/{years_to_load} anos carregados, "
          f"{len(combined)} jogos ({fontes_usadas}).")
    return combined


def _history_scope(tour: str, tier: Optional[str]) -> str:
    if str(tour).strip().casefold() == "atp" and str(tier or "").strip() == "Challenger 125":
        return "challenger_125"
    return "main"


def history_scope_summary(history: pd.DataFrame) -> dict:
    """Telemetria auditável da composição do histórico usado no relatório."""
    if history.empty:
        return {
            "mode": history.attrs.get("history_scope") or "EMPTY",
            "rows_total": 0,
            "rows_main": 0,
            "rows_challenger": 0,
        }
    scope = history.get("_history_competition_scope")
    counts = scope.value_counts().to_dict() if scope is not None else {}
    return {
        "mode": history.attrs.get("history_scope") or "LEGACY_UNTAGGED",
        "rows_total": int(len(history)),
        "rows_main": int(counts.get("main", 0)),
        "rows_challenger": int(counts.get("challenger", 0)),
    }


def filter_history_scope(history: pd.DataFrame, scope: str) -> pd.DataFrame:
    """Vista factual por circuito, sem alterar o DataFrame combinado."""
    column = history.get("_history_competition_scope")
    if history.empty or column is None:
        return history.iloc[0:0].copy()
    result = history[column == str(scope)].copy()
    result.attrs["history_scope"] = str(scope).upper()
    result.attrs["history_cache_key"] = (
        history.attrs.get("history_cache_key"), str(scope)
    )
    return result


def get_history(tour: str, tier: Optional[str] = None) -> pd.DataFrame:
    """
    Devolve o histórico de jogos disponível para o tour ('atp'/'wta'),
    tentando as fontes por ordem até uma funcionar. Cacheia em memória
    durante a execução do script (o workflow corre e termina, por isso
    não há necessidade de cache persistente).
    """
    normalized_tour = str(tour).strip().casefold()
    scope = _history_scope(normalized_tour, tier)
    cache_key = f"{normalized_tour}:{scope}"
    with _HISTORY_CACHE_LOCK:
        if cache_key in _HISTORY_CACHE:
            return _HISTORY_CACHE[cache_key]

        year = datetime.now(timezone.utc).year

        df = _load_tennismylife(
            normalized_tour,
            include_challenger=(
                normalized_tour == "atp" and scope == "challenger_125"
            ),
        )
        source = (
            "tennismylife (ATP principal + Challenger)"
            if scope == "challenger_125"
            else f"tennismylife ({normalized_tour.upper()} principal)"
        )

        if df is None or df.empty:
            if normalized_tour == "atp":
                df = _load_sackmann(normalized_tour, year)
            source = "sackmann"
            # Para WTA não tentamos Sackmann: passamos ao tennis-data abaixo.
        if df is None or df.empty:
            df = _load_tennisdata_couk_multi_year(
                normalized_tour, HISTORY_YEARS_TO_LOAD
            )
            source = "tennisdata.co.uk (multi-ano)"
        if (df is None or df.empty) and normalized_tour == "atp":
            # O histórico Valuebetennis já é persistido no repositório para a
            # leitura de odds ATP.  Também contém identidade, data, piso,
            # resultado, score e formato — informação factual suficiente para
            # H2H, forma, piso, margens e cenários por sets.  Usá-lo apenas
            # depois de todas as fontes principais falharem impede que um
            # timeout transitório do TennisMyLife transforme todo o ATP em
            # relatórios nulos.  O cache é lido sem rede e a proveniência fica
            # explícita; estatísticas de serviço inexistentes continuam N/D.
            cache_dir = _SYSTEM_HISTORY_SNAPSHOTS_PATH.parent / "history_cache"
            licensed = valuebetennis_history.load_history(
                cache_dir, refresh_current=False,
            )
            if not licensed.empty:
                if scope == "main":
                    column = licensed.get("_history_competition_scope")
                    if column is not None:
                        licensed = licensed[column == "main"].copy()
                else:
                    licensed = licensed.copy()
                licensed.attrs.update({
                    "history_scope": (
                        "ATP_MAIN_PLUS_CHALLENGER_LICENSED_FALLBACK"
                        if scope == "challenger_125"
                        else "ATP_MAIN_LICENSED_FALLBACK"
                    ),
                    "history_fallback": True,
                    "history_source": valuebetennis_history.SOURCE_NAME,
                    "history_source_license": valuebetennis_history.SOURCE_LICENSE,
                })
                df = licensed
                source = "Valuebetennis local licenciado (fallback factual)"
        if df is None:
            print(f"[aviso] nenhuma fonte histórica disponível para {normalized_tour}.")
            df = pd.DataFrame()
            source = "nenhuma"

        if not df.attrs.get("history_scope"):
            df.attrs["history_scope"] = (
                "ATP_MAIN_PLUS_CHALLENGER_FALLBACK_UNAVAILABLE"
                if scope == "challenger_125" else f"{normalized_tour.upper()}_MAIN"
            )
        df.attrs.setdefault("history_source", source)
        df.attrs.setdefault("history_fallback", not source.startswith("tennismylife"))
        df.attrs["history_cache_key"] = cache_key
        print(
            f"[info] histórico {normalized_tour}/{scope} carregado de: "
            f"{source} ({len(df)} linhas)"
        )
        if not df.empty:
            print(f"[info] colunas disponíveis: {list(df.columns)}")
        _HISTORY_CACHE[cache_key] = df
        return df


def get_historical_odds_history(
    tour: str, *, refresh_current: bool | None = None,
) -> pd.DataFrame:
    """Devolve o histórico com odds observadas para a leitura por faixa.

    O TennisMyLife é a melhor fonte operacional para o histórico ATP, mas
    não publica colunas de odds. O tennis-data.co.uk contém essas colunas para
    ATP e WTA (B365/Avg/PS), incluindo os scores por set usados para calcular
    a margem de games. Esta função é deliberadamente separada de
    :func:`get_history`: as odds históricas enriquecem apenas o bloco
    descritivo do relatório e nunca substituem os dados factuais do motor.
    """
    normalized_tour = str(tour or "").strip().lower()
    if normalized_tour not in {"atp", "wta"}:
        return pd.DataFrame()
    # Os payloads dos jogos são construídos em paralelo. Sem serializar este
    # primeiro carregamento, várias threads descarregavam os mesmos dez anos
    # antes de qualquer uma preencher a cache.
    with _HISTORY_CACHE_LOCK:
        if normalized_tour in _HISTORICAL_ODDS_HISTORY_CACHE:
            return _HISTORICAL_ODDS_HISTORY_CACHE[normalized_tour]

        if normalized_tour == "atp":
            cache_dir = _SYSTEM_HISTORY_SNAPSHOTS_PATH.parent / "history_cache"
            if refresh_current is None:
                df = valuebetennis_history.load_history(cache_dir)
            else:
                df = valuebetennis_history.load_history(
                    cache_dir, refresh_current=refresh_current,
                )
            if df.empty:
                # Compatibility fallback for installations that already have
                # an authorised legacy ATP cache but have not populated the
                # licensed Valuebetennis cache yet.
                legacy = _load_tennisdata_couk_multi_year(
                    normalized_tour, HISTORY_YEARS_TO_LOAD
                )
                df = legacy if legacy is not None else pd.DataFrame()
        else:
            df = _load_tennisdata_couk_multi_year(
                normalized_tour, HISTORY_YEARS_TO_LOAD
            )
        if df is None:
            df = pd.DataFrame()
        source = "cache histórica local" if not df.empty else "sem cache externa"
        print(
            f"[info] histórico externo de odds {normalized_tour}: "
            f"{source} ({len(df)} linhas); contexto canónico independente ativo."
        )
        _HISTORICAL_ODDS_HISTORY_CACHE[normalized_tour] = df
        return df


def _canonical_snapshot_key(snapshot: dict) -> str:
    """Chave estável para não contar a mesma partida mais do que uma vez.

    É o mesmo princípio usado pelo Excel ``Fenzobot_Historico_do_Sistema``:
    uma partida é representada pelo primeiro snapshot pré-jogo, nunca pelas
    várias versões do respetivo HTML.
    """
    canonical = str(snapshot.get("canonical_match_instance_id") or "").strip()
    if canonical:
        return canonical
    players = []
    for side in ("player_a", "player_b"):
        person = snapshot.get(side) or {}
        if isinstance(person, dict):
            players.append(
                _normalize_name(str(person.get("id") or person.get("name") or ""))
            )
    return "|".join((
        str(snapshot.get("tour") or "").strip().casefold(),
        str(snapshot.get("match_id") or snapshot.get("key") or "").strip(),
        str(snapshot.get("commence_time_utc") or "")[:10],
        ";".join(sorted(item for item in players if item)),
    ))


def _load_canonical_snapshot_odds(tour: str) -> list[dict]:
    """Lê o mesmo arquivo local que alimenta o Excel histórico.

    Não chama o Drive, não cria custo e não usa relatórios HTML. Os snapshots
    já são artefactos persistidos do próprio Fenzobot; selecionamos a primeira
    observação por partida de forma defensiva também aqui.
    """
    normalized = str(tour or "").strip().casefold()
    if normalized in _CANONICAL_SNAPSHOT_ODDS_CACHE:
        return _CANONICAL_SNAPSHOT_ODDS_CACHE[normalized]
    try:
        document = json.loads(_SYSTEM_HISTORY_SNAPSHOTS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        _CANONICAL_SNAPSHOT_ODDS_CACHE[normalized] = []
        return []
    raw = document.get("snapshots") if isinstance(document, dict) else []
    selected: dict[str, dict] = {}
    for candidate in raw if isinstance(raw, list) else []:
        if not isinstance(candidate, dict):
            continue
        if str(candidate.get("tour") or "").strip().casefold() != normalized:
            continue
        outcome = candidate.get("outcome") or {}
        odds = candidate.get("market_odds_decimal") or {}
        if not isinstance(outcome, dict) or outcome.get("winner_side") not in {"a", "b"}:
            continue
        if not isinstance(odds, dict) or len(odds) < 2:
            continue
        key = _canonical_snapshot_key(candidate)
        previous = selected.get(key)
        if previous is None or str(candidate.get("analyzed_at_utc") or "9999") < str(previous.get("analyzed_at_utc") or "9999"):
            selected[key] = candidate
    result = list(selected.values())
    _CANONICAL_SNAPSHOT_ODDS_CACHE[normalized] = result
    return result


def compute_canonical_snapshot_odds_context(
    tour: str,
    player: str,
    current_odd: object,
    current_start_utc: object,
) -> Optional[dict]:
    """Contexto de Moneyline do arquivo canónico que gera o Excel histórico.

    É deliberadamente separado do histórico externo com scores completos:
    responde apenas à pergunta factual de vitória por faixa de odd. O corte
    temporal impede que uma partida posterior ao jogo em análise entre no
    relatório; resultados/linhas de handicap não são inventados a partir dele.
    """
    try:
        target_odd = float(current_odd)
    except (TypeError, ValueError):
        return None
    if target_odd <= 1:
        return None
    try:
        cutoff = pd.Timestamp(current_start_utc, tz="UTC")
    except (TypeError, ValueError):
        return None

    bands = (
        (1.20, 1.25), (1.26, 1.30), (1.31, 1.40), (1.41, 1.50),
        (1.51, 1.60), (1.61, 1.80), (1.81, 2.00), (2.01, 2.09),
        (2.10, 2.30), (2.31, 2.60), (2.61, 3.00), (3.01, 3.50),
        (3.51, 4.50), (4.51, 6.00), (6.01, 10.00),
    )
    exact_label = next(
        (f"{low:.2f}-{high:.2f}" for low, high in bands if low <= target_odd <= high),
        None,
    )
    target_name = _normalize_name(player)
    rows: list[tuple[float, bool]] = []
    for snapshot in _load_canonical_snapshot_odds(tour):
        try:
            start = pd.Timestamp(snapshot.get("commence_time_utc"), tz="UTC")
        except (TypeError, ValueError):
            continue
        if start >= cutoff:
            continue
        players = (snapshot.get("player_a") or {}, snapshot.get("player_b") or {})
        odds = snapshot.get("market_odds_decimal") or {}
        winner_side = (snapshot.get("outcome") or {}).get("winner_side")
        for index, person in enumerate(players):
            if not isinstance(person, dict) or _normalize_name(person.get("name")) != target_name:
                continue
            name = person.get("name")
            try:
                observed_odd = float(odds.get(name))
            except (TypeError, ValueError):
                continue
            if observed_odd <= 1:
                continue
            rows.append((observed_odd, winner_side == ("a" if index == 0 else "b")))

    if not rows:
        return None

    def describe(values: list[tuple[float, bool]]) -> dict:
        wins = sum(int(won) for _, won in values)
        return {
            "n": len(values), "wins": wins, "losses": len(values) - wins,
            "win_rate_pct": round(100 * wins / len(values), 1) if values else None,
        }

    exact = []
    if exact_label:
        low, high = next((lo, hi) for lo, hi in bands if f"{lo:.2f}-{hi:.2f}" == exact_label)
        exact = [(odd, won) for odd, won in rows if low <= odd <= high]
    return {
        "source": "Fenzobot · histórico canónico",
        "rule": "primeiro snapshot pré-jogo por partida; apenas resultados anteriores ao jogo atual",
        "exact_band": exact_label,
        "exact": describe(exact) if exact else None,
        "general": describe(rows),
    }


# --------------------------------------------------------------------- #
# 2b. Correspondência de nomes com tolerância (acentos, maiúsculas, e
#     pequenas variações de grafia entre o matchstat e o histórico)
# --------------------------------------------------------------------- #
_NAME_INDEX_CACHE: dict[object, dict[str, str]] = {}

# Variações completas confirmadas nos feeds operacionais e no histórico.
# São equivalências exatas auditadas, não fuzzy matching permissivo.
_HISTORICAL_EXACT_NAME_ALIASES: dict[str, tuple[str, ...]] = {
    "paula badosa gibert": ("paula badosa",),
    "leylah annie fernandez": ("leylah fernandez",),
    "jaume antoni munar clar": ("jaume munar",),
    "taylor fritz": ("taylor harry fritz",),
}


def _normalize_name(name: str) -> str:
    if not name:
        return ""
    nfkd = unicodedata.normalize("NFKD", name)
    ascii_name = "".join(c for c in nfkd if not unicodedata.combining(c))
    # Pontuação varia entre fontes ("Merida D." vs "Merida D"). Mantemos
    # apenas letras/números e colapsamos espaços, sem tornar o fuzzy matching
    # mais permissivo.
    clean = "".join(c if c.isalnum() else " " for c in ascii_name)
    return " ".join(clean.lower().split())


def _rapidapi_event_identity_name(name: object) -> str:
    """Chave determinística para formatos completo/inicial da RapidAPI.

    A API alterna entre ``Nome Apelido``, ``N. Apelido`` e ``Apelido N.``.
    Reduzimos todos para ``inicial:apelido-final``. Isto não é fuzzy matching:
    ambos os jogadores do encontro têm de coincidir exatamente nesta chave,
    além dos restantes controlos de identidade, tempo e estado.
    """
    normalized = _normalize_name(str(name or ""))
    tokens = normalized.split()
    if len(tokens) < 2:
        return normalized
    if len(tokens[-1]) == 1:
        initial, surname = tokens[-1], tokens[-2]
    else:
        initial, surname = tokens[0][0], tokens[-1]
    return f"{initial}:{surname}"


_RAPIDAPI_EXACT_NAME_ALIASES = {
    "cori gauff": "coco gauff",
    "coco gauff": "coco gauff",
}


def _rapidapi_exact_name_key(name: object) -> str:
    """Nome completo normalizado, com apenas aliases públicos auditados."""
    normalized = _normalize_name(str(name or ""))
    return _RAPIDAPI_EXACT_NAME_ALIASES.get(normalized, normalized)


def _rapidapi_is_initial_name_form(name: object) -> bool:
    tokens = _normalize_name(str(name or "")).split()
    return len(tokens) >= 2 and (len(tokens[0]) == 1 or len(tokens[-1]) == 1)


def _rapidapi_provider_name_matches(expected: object, provider: object) -> bool:
    """Aceita abreviação só quando o fornecedor a apresentou explicitamente."""
    if _rapidapi_exact_name_key(expected) == _rapidapi_exact_name_key(provider):
        return bool(_rapidapi_exact_name_key(expected))
    return (_rapidapi_is_initial_name_form(provider)
            and _rapidapi_event_identity_name(expected) == _rapidapi_event_identity_name(provider))


def _rapidapi_pair_orientation(expected_a: object, expected_b: object,
                                provider_a: object, provider_b: object) -> Optional[str]:
    if (_rapidapi_provider_name_matches(expected_a, provider_a)
            and _rapidapi_provider_name_matches(expected_b, provider_b)):
        return "direct"
    if (_rapidapi_provider_name_matches(expected_a, provider_b)
            and _rapidapi_provider_name_matches(expected_b, provider_a)):
        return "reverse"
    return None


def _rapidapi_pair_orientation_by_ids(expected_a: object, expected_b: object,
                                      provider_a: object, provider_b: object) -> Optional[str]:
    """Confirma a ordem do par por IDs, sem inferir quando falta um deles."""
    values = (expected_a, expected_b, provider_a, provider_b)
    if any(value in (None, "") for value in values):
        return None
    ea, eb, pa, pb = (str(value).strip() for value in values)
    if not all((ea, eb, pa, pb)) or ea == eb or pa == pb:
        return None
    if ea == pa and eb == pb:
        return "direct"
    if ea == pb and eb == pa:
        return "reverse"
    return None


def _rapidapi_event_name_variants(name: object) -> list[str]:
    """Devolve grafias estruturais completas e por inicial para qualquer nome."""
    value = str(name or "").strip()
    if not value:
        return []
    tokens = _normalize_name(value).split()
    aliases = {
        "cori gauff": ("Coco Gauff",),
        "coco gauff": ("Cori Gauff",),
    }
    variants = [value, *aliases.get(_normalize_name(value), ())]
    if len(tokens) >= 2:
        if len(tokens[-1]) == 1:
            initial = tokens[-1].upper()
            surname_tokens = tokens[:-1]
        else:
            initial = tokens[0][0].upper()
            surname_tokens = tokens[1:]
        surname = " ".join(part.capitalize() for part in surname_tokens)
        if surname:
            variants.extend((f"{initial}. {surname}", f"{surname} {initial}."))
            # Alguns feeds omitem nomes intermédios; a identidade continua a
            # exigir a mesma inicial e o mesmo apelido final nos dois lados.
            final_surname = surname_tokens[-1].capitalize()
            variants.extend((f"{initial}. {final_surname}", f"{final_surname} {initial}."))
    # Desduplica pela forma normalizada, sem alterar a grafia enviada à API.
    seen: set[str] = set()
    result = []
    for item in variants:
        normalized = _normalize_name(item)
        if normalized and normalized not in seen:
            seen.add(normalized)
            result.append(item)
    return result


def _normalize_surface_family(surface: object) -> Optional[str]:
    """Reduz variantes das fontes à família física do piso.

    Indoor/outdoor é uma dimensão separada: ``Indoor Hard``, ``Hardcourt`` e
    ``Outdoor Hard`` pertencem todos à família ``hard``.
    """
    if surface is None or pd.isna(surface):
        return None
    value = _normalize_name(str(surface)).replace("-", " ").replace("_", " ")
    aliases = (
        ("hard", ("hard", "hardcourt", "cimento", "dur")),
        ("clay", ("clay", "saibro", "terra batida", "terre battue")),
        ("grass", ("grass", "relva", "grama", "gazon")),
        ("carpet", ("carpet", "alcatifa", "moquette")),
    )
    for family, terms in aliases:
        if any(term in value for term in terms):
            return family
    return None


def _structural_name_candidates(normalized_name: str) -> list[str]:
    """Variantes exatas e conservadoras para fontes no formato Apelido I."""
    parts = normalized_name.split()
    if len(parts) < 2:
        return []
    initial = parts[0][0]
    surnames = parts[1:]
    candidates = [f"{' '.join(surnames)} {initial}"]
    # Algumas fontes descartam um dos apelidos. Aceitamos apenas igualdade
    # exata nestas variantes curtas para não aproximar jogadores diferentes.
    candidates.extend(f"{surname} {initial}" for surname in surnames)
    return list(dict.fromkeys(candidates))


def _build_name_index(history: pd.DataFrame) -> dict[str, str]:
    """Índice nome_normalizado -> nome tal como aparece no histórico.
    Cacheado por CONTEÚDO (nº de linhas + colunas), não por id(history).

    CORREÇÃO CRÍTICA (15/08/2026, log real): a versão anterior usava
    id(history) como chave — o endereço de memória do objeto. Como o
    histórico é recarregado várias vezes ao longo de uma execução (uma
    nova instância de DataFrame a cada chamada a get_history), o Python
    pode REUTILIZAR o mesmo endereço de memória depois do DataFrame
    anterior ser libertado (garbage collection) — fazendo esta cache
    devolver por engano o índice de nomes DE OUTRO TOUR (ex: WTA a usar
    a cache construída para o ATP, onde nenhum nome WTA existe).
    Confirmado no log: resolve_player_name falhava para TODAS as
    jogadoras WTA, incluindo top-10 óbvias (Swiatek, Sabalenka, Gauff),
    o que só faz sentido com a cache "cruzada" entre tours. As colunas
    diferem sempre entre ATP (TennisMyLife) e WTA (tennis-data.co.uk),
    por isso usá-las na chave elimina a colisão."""
    identity_sample = tuple(
        str(value)
        for column in ("winner_name", "loser_name")
        if column in history.columns
        for value in (
            history[column].head(2).tolist() + history[column].tail(2).tolist()
        )
    )
    key = history.attrs.get("history_cache_key") or (
        len(history), tuple(history.columns), history.attrs.get("history_scope"),
        identity_sample,
    )
    if key in _NAME_INDEX_CACHE:
        return _NAME_INDEX_CACHE[key]

    names = set()
    if "winner_name" in history.columns:
        names.update(history["winner_name"].dropna().unique())
    if "loser_name" in history.columns:
        names.update(history["loser_name"].dropna().unique())

    index = {_normalize_name(n): n for n in names}
    _NAME_INDEX_CACHE[key] = index
    return index


def resolve_player_name(history: pd.DataFrame, name: str) -> Optional[str]:
    """
    Devolve o nome tal como aparece no histórico, tolerando acentos,
    maiúsculas/minúsculas diferentes, e pequenas variações de grafia
    (via correspondência aproximada). None se não houver nada suficiente-
    mente parecido — preferimos "sem dados" a arriscar juntar dois
    jogadores diferentes.

    CORREÇÃO (15/08/2026, log real): confirmado que resolve_player_name
    falhava para 100% das jogadoras WTA (incluindo top-10 óbvias tipo
    Swiatek/Sabalenka), mesmo sem acentos — descartando erro de
    acentuação. Suspeita forte (não 100% confirmada por falta de acesso
    direto aos dados brutos): a tennis-data.co.uk regista os nomes no
    formato "Apelido Inicial." (ex: "Swiatek I."), não "Nome Apelido"
    como as outras fontes — um formato estruturalmente diferente que
    nenhum limiar de correspondência aproximada resolve. Acrescentado um
    fallback específico para este formato, tentado só se os métodos
    normais falharem — não pode piorar nada, só ajudar se a suspeita
    estiver certa. Fica também um diagnóstico em main.py a mostrar
    amostras reais, para confirmar de vez se isto bastou.
    """
    if history.empty:
        return None

    index = _build_name_index(history)
    normalized_input = _normalize_name(name)

    if normalized_input in index:
        return index[normalized_input]

    for audited_alias in _HISTORICAL_EXACT_NAME_ALIASES.get(
        normalized_input, ()
    ):
        if audited_alias in index:
            return index[audited_alias]

    for candidate in _structural_name_candidates(normalized_input):
        if candidate in index:
            return index[candidate]

    close = difflib.get_close_matches(normalized_input, index.keys(), n=1, cutoff=0.88)
    if close:
        return index[close[0]]

    # Fallback: formato "Apelido Inicial." (ex: tennis-data.co.uk)
    # CORREÇÃO (16/08/2026, log real): antes assumia "apelido = última
    # palavra", o que falhava sistematicamente em apelidos compostos de
    # 2+ palavras (ex: "Jessica Bouzas Maneiro" — via só "Maneiro",
    # nunca batia com "Bouzas Maneiro J." no histórico). Agora usa
    # "apelido = tudo depois do primeiro nome", que lida com os dois casos.
    candidates = _structural_name_candidates(normalized_input)
    if candidates:
        candidato = candidates[0]
        if candidato in index:
            return index[candidato]
        close2 = difflib.get_close_matches(candidato, index.keys(), n=1, cutoff=0.85)
        if close2:
            return index[close2[0]]

    return None


def diagnose_player_name_resolution(history: pd.DataFrame, name: str,
                                    limit: int = 3) -> dict:
    """Explica uma falha de resolução sem alterar o limiar de segurança."""
    if history.empty:
        return {"resolved": None, "reason": "historico_vazio", "candidates": []}
    index = _build_name_index(history)
    resolved = resolve_player_name(history, name)
    normalized = _normalize_name(name)
    probes = [normalized, *_structural_name_candidates(normalized)]
    nearby: list[str] = []
    for probe in probes:
        for match in difflib.get_close_matches(probe, index.keys(), n=limit, cutoff=0.55):
            original = index[match]
            if original not in nearby:
                nearby.append(original)
    return {
        "resolved": resolved,
        "reason": None if resolved else "sem_correspondencia_segura",
        "candidates": nearby[:limit],
    }


# --------------------------------------------------------------------- #
# 3. Features derivadas do histórico (H2H, forma, piso, fadiga)
# --------------------------------------------------------------------- #
def compute_h2h(
    history: pd.DataFrame, player_a: str, player_b: str,
    surface: Optional[str] = None, *,
    competition_policy: Optional[dict] = None,
) -> Optional[dict]:
    """
    Devolve {'overall': {...} ou None, 'on_surface': {...} ou None,
    'surface': str} — SEMPRE os dois números separados (carreira toda e
    específico do piso), nunca só um a substituir o outro, para o Claude
    poder comentar a diferença (ex: equilibrados na carreira, mas um
    domina claramente neste piso). None se não houver H2H nenhum.
    """
    if history.empty or "winner_name" not in history.columns:
        return None

    resolved_a = resolve_player_name(history, player_a)
    resolved_b = resolve_player_name(history, player_b)
    if resolved_a is None or resolved_b is None:
        return None
    player_a, player_b = resolved_a, resolved_b

    mask = (
        ((history["winner_name"] == player_a) & (history["loser_name"] == player_b))
        | ((history["winner_name"] == player_b) & (history["loser_name"] == player_a))
    )
    subset = history[mask]
    if subset.empty:
        return None

    def _tally(df: pd.DataFrame) -> dict:
        return {
            "a_wins": int((df["winner_name"] == player_a).sum()),
            "b_wins": int((df["winner_name"] == player_b).sum()),
            "total_matches": len(df),
        }

    overall = _tally(subset)
    policy_active = bool((competition_policy or {}).get("active"))

    def _competition_tally(df: pd.DataFrame) -> dict:
        record = competition_evidence.weighted_binary_record(
            df.to_dict("records"),
            lambda row: row.get("winner_name") == player_a,
            active=policy_active,
            policy=competition_policy,
        )
        if not policy_active:
            return {}
        return {
            "weighted_a_wins": record.get("weighted_wins"),
            "weighted_b_wins": record.get("weighted_losses"),
            "weighted_total_matches": record.get("weighted_matches"),
            "competition_evidence": record.get("competition_evidence"),
        }

    overall.update(_competition_tally(subset))

    # NOVO (22/08/2026, a pedido): H2H PONDERADO PELA RECÊNCIA. Um 3-0 de
    # há 5 anos diz muito menos sobre hoje do que um 2-1 dos últimos 18
    # meses — jogadores mudam de nível ano a ano. Além do contador cru
    # (que continua a servir para "4-3 na carreira"), calcula-se uma
    # quota ponderada em que cada confronto vale mais quanto mais recente
    # for. Decaimento exponencial suave: meia-vida de ~2 anos (um jogo de
    # há 2 anos pesa metade de um de agora), nunca zero (o passado conta
    # sempre alguma coisa). Só se calcula se houver datas utilizáveis.
    def _recency_view(
        rows: pd.DataFrame, *, competition_weight_column: str | None = None,
    ) -> Optional[dict]:
        if rows.empty or "tourney_date" not in rows.columns:
            return None
        dates = pd.to_datetime(
            rows["tourney_date"], format="%Y%m%d", errors="coerce"
        )
        if not dates.notna().any():
            return None
        newest = dates.max()
        half_life_days = 730.0
        wa = wb = 0.0
        for idx, row in rows.iterrows():
            match_date = dates.get(idx)
            recency_weight = (
                0.5
                if pd.isna(match_date)
                else 0.5 ** ((newest - match_date).days / half_life_days)
            )
            competition_weight = (
                float(row.get(competition_weight_column, 0.0))
                if competition_weight_column
                else 1.0
            )
            weight = recency_weight * competition_weight
            if row.get("winner_name") == player_a:
                wa += weight
            elif row.get("winner_name") == player_b:
                wb += weight
        total_weight = wa + wb
        if total_weight <= 0:
            return None
        return {
            "a_share_pct": round(100.0 * wa / total_weight, 1),
            "b_share_pct": round(100.0 * wb / total_weight, 1),
            "lider": player_a if wa > wb else (
                player_b if wb > wa else "igual"
            ),
        }

    raw_weighted_recency = _recency_view(subset)
    weighted = raw_weighted_recency
    if policy_active:
        observations = competition_evidence.weighted_observations(
            subset.to_dict("records"),
            active=True,
            policy=competition_policy,
        )
        evidence = observations.get("competition_evidence") or {}
        if evidence.get("eligible_for_performance") is True:
            eligible_rows = pd.DataFrame([
                {**record, "_competition_weight": weight}
                for record, weight in observations.get("records", [])
                if weight > 0
            ])
            weighted = _recency_view(
                eligible_rows,
                competition_weight_column="_competition_weight",
            )
        else:
            weighted = None

    on_surface = None
    subset_surface = subset.iloc[0:0]
    surface_family = _normalize_surface_family(surface)
    if surface_family and "surface" in history.columns:
        historical_families = subset["surface"].map(_normalize_surface_family)
        subset_surface = subset[historical_families == surface_family]
        if not subset_surface.empty:
            on_surface = _tally(subset_surface)
            on_surface.update(_competition_tally(subset_surface))

    resolved_surface_matches = 0
    if "surface" in subset.columns:
        resolved_surface_matches = int(
            subset["surface"].map(_normalize_surface_family).notna().sum()
        )
    surface_status = (
        "NOT_APPLICABLE" if not surface_family
        else "AVAILABLE" if on_surface is not None
        else "NONE_OBSERVED" if resolved_surface_matches == len(subset)
        else "UNAVAILABLE"
    )
    surface_reason = {
        "NOT_APPLICABLE": "current_surface_unavailable",
        "AVAILABLE": None,
        "NONE_OBSERVED": "no_prior_head_to_head_on_surface_observed",
        "UNAVAILABLE": "historical_h2h_surface_unresolved",
    }[surface_status]
    return {
        "overall": overall,
        "on_surface": on_surface,
        "surface": surface,
        "surface_family": surface_family,
        "weighted_recency": weighted,
        "raw_weighted_recency": raw_weighted_recency,
        "coverage": {
            "overall": {
                "status": "AVAILABLE",
                "source": "local_history",
                "reason": None,
                "observed_matches": len(subset),
            },
            "surface": {
                "status": surface_status,
                "source": "local_history",
                "reason": surface_reason,
                "observed_matches": len(subset_surface) if surface_family else 0,
                "surface_resolved_matches": resolved_surface_matches,
                "total_h2h_matches": len(subset),
            },
        },
    }


def assess_local_h2h_coverage(
    history: pd.DataFrame,
    player_a: str,
    player_b: str,
    surface: Optional[str] = None,
) -> dict:
    """Describe whether local history was searchable, including verified zeroes."""
    unavailable = {
        "overall": {
            "status": "UNAVAILABLE", "source": "local_history",
            "reason": "local_history_unavailable",
        },
        "surface": {
            "status": "UNAVAILABLE", "source": "local_history",
            "reason": "local_history_unavailable",
        },
    }
    required = {"winner_name", "loser_name"}
    if history.empty or not required.issubset(history.columns):
        return unavailable

    resolved_a = resolve_player_name(history, player_a)
    resolved_b = resolve_player_name(history, player_b)
    if resolved_a is None or resolved_b is None:
        reason = "player_identity_unavailable_in_local_history"
        return {
            "overall": {"status": "UNAVAILABLE", "source": "local_history", "reason": reason},
            "surface": {"status": "UNAVAILABLE", "source": "local_history", "reason": reason},
        }

    mask = (
        ((history["winner_name"] == resolved_a) & (history["loser_name"] == resolved_b))
        | ((history["winner_name"] == resolved_b) & (history["loser_name"] == resolved_a))
    )
    subset = history[mask]
    family = _normalize_surface_family(surface)
    if subset.empty:
        surface_status = "NONE_OBSERVED" if family else "NOT_APPLICABLE"
        return {
            "overall": {
                "status": "NONE_OBSERVED", "source": "local_history",
                "reason": "no_prior_head_to_head_observed", "observed_matches": 0,
            },
            "surface": {
                "status": surface_status, "source": "local_history",
                "reason": (
                    "no_prior_head_to_head_observed"
                    if family else "current_surface_unavailable"
                ),
                "observed_matches": 0, "surface_resolved_matches": 0,
                "total_h2h_matches": 0,
            },
        }

    computed = compute_h2h(history, player_a, player_b, surface)
    return (computed or {}).get("coverage") or unavailable


def compute_current_season_record(
    history: pd.DataFrame, player: str, *,
    competition_policy: Optional[dict] = None,
) -> Optional[dict]:
    """
    Jogos e vitórias do jogador na ÉPOCA ATUAL (ano corrente) — o dado que
    distingue um jogador em atividade de um ex-campeão que mal joga. Um
    "registo de carreira em hard de 66%" quer dizer pouco se o jogador só
    tem 1-2 jogos esta época. None se não houver dados de data.
    """
    if history.empty or "tourney_date" not in history.columns:
        return None

    resolved = resolve_player_name(history, player)
    if resolved is None:
        return None
    player = resolved

    played = history[(history["winner_name"] == player) | (history["loser_name"] == player)].copy()
    if played.empty:
        return None

    played["_date"] = pd.to_datetime(played["tourney_date"], format="%Y%m%d", errors="coerce")
    current_year = datetime.now(timezone.utc).year
    this_season = played[played["_date"].dt.year == current_year]

    record = competition_evidence.weighted_binary_record(
        this_season.to_dict("records"),
        lambda row: row.get("winner_name") == player,
        active=bool((competition_policy or {}).get("active")),
        policy=competition_policy,
    )
    return {"season": current_year, **record}


def indoor_outdoor_context(surface: object) -> Optional[str]:
    """Resolve the provider's explicit venue context without guessing unknowns."""
    if surface is None or pd.isna(surface):
        return None
    normalized = _normalize_name(str(surface)).replace("_", " ")
    if not normalized:
        return None
    if (
        normalized.startswith("i ")
        or "indoor" in normalized
        or "interieur" in normalized
        or "int rieur" in normalized
    ):
        return "indoor"
    if "outdoor" in normalized:
        return "outdoor"
    # The tournament-info contract uses I.hard for indoor and the plain
    # physical surfaces for outdoor events.
    if normalized in {"hard", "hardcourt", "clay", "grass"}:
        return "outdoor"
    return None


def _row_indoor_outdoor_context(row: Mapping) -> Optional[str]:
    """Read explicit local/API venue fields in decreasing order of precision."""
    for column in ("indoor", "Indoor", "isIndoor", "is_indoor"):
        if column not in row:
            continue
        value = row.get(column)
        if value is None or pd.isna(value):
            continue
        if isinstance(value, bool):
            return "indoor" if value else "outdoor"
        normalized = str(value).strip().casefold()
        if normalized in {"i", "indoor", "1", "true", "yes"}:
            return "indoor"
        if normalized in {"o", "outdoor", "0", "false", "no"}:
            return "outdoor"

    for column in ("Court", "court", "surface", "Surface"):
        value = row.get(column)
        if isinstance(value, Mapping):
            value = value.get("name")
        context = indoor_outdoor_context(value)
        if context is not None:
            return context

    tournament = row.get("tournament")
    if isinstance(tournament, Mapping):
        court = tournament.get("court")
        if isinstance(court, Mapping):
            court = court.get("name")
        context = indoor_outdoor_context(court)
        if context is not None:
            return context
        court_id = tournament.get("courtId") or tournament.get("court_id")
    else:
        court_id = None
    court_id = court_id or row.get("courtId") or row.get("court_id")
    try:
        normalized_id = str(int(float(court_id)))
    except (TypeError, ValueError):
        return None
    if normalized_id == "3":
        return "indoor"
    if normalized_id in {"1", "2", "5"}:
        return "outdoor"
    # Carpet (4) is not promoted: the provider does not declare its venue.
    return None


def _indoor_outdoor_recent_records(
    recent_matches: Optional[list], player_id: object, before: Optional[datetime],
) -> dict[str, list[dict]]:
    records = {"indoor": [], "outdoor": []}
    if player_id is None:
        return records
    player_key = str(player_id)
    cutoff = pd.Timestamp(before) if before is not None else None
    for match in recent_matches or []:
        if not isinstance(match, dict):
            continue
        p1 = match.get("player1Id") or (match.get("player1") or {}).get("id")
        p2 = match.get("player2Id") or (match.get("player2") or {}).get("id")
        if player_key not in {str(p1), str(p2)}:
            continue
        if cutoff is not None:
            match_date = pd.to_datetime(match.get("date"), errors="coerce", utc=True)
            if pd.isna(match_date):
                continue
            comparable_cutoff = cutoff.tz_localize("UTC") if cutoff.tzinfo is None else cutoff
            if match_date >= comparable_cutoff:
                continue
        context = _row_indoor_outdoor_context(match)
        winner = match.get("match_winner") or match.get("winnerId") or match.get("winner")
        if context is None or winner is None:
            continue
        records[context].append({
            **match,
            "_player_won": str(winner) == player_key,
        })
    return records


def merge_indoor_outdoor_fallback(primary: Optional[dict], fallback: Optional[dict]) -> Optional[dict]:
    """Fill missing contexts only; never double-count overlapping sources."""
    result = dict(primary or {})
    for context in ("indoor", "outdoor"):
        if not result.get(context) and (fallback or {}).get(context):
            result[context] = fallback[context]
    return result if any(result.get(key) for key in ("indoor", "outdoor")) else None


def compute_indoor_outdoor_from_recent(
    recent_matches: Optional[list], player_id: object, before: Optional[datetime], *,
    competition_policy: Optional[dict] = None,
) -> Optional[dict]:
    """Build match-level venue records from already-fetched past matches."""
    grouped = _indoor_outdoor_recent_records(recent_matches, player_id, before)
    result: dict = {}
    for context, rows in grouped.items():
        if not rows:
            result[context] = None
            continue
        record = competition_evidence.weighted_binary_record(
            rows,
            lambda row: bool(row.get("_player_won")),
            active=bool((competition_policy or {}).get("active")),
            policy=competition_policy,
        )
        record["source"] = "rapidapi_player_past_matches"
        result[context] = record
    return result if any(result.values()) else None


def compute_indoor_outdoor_from_perf_breakdown(rich: Optional[dict]) -> Optional[dict]:
    """Use the persisted provider aggregate only where policy permits it."""
    by_surface = (rich or {}).get("by_surface") or {}

    def _combine(keys: tuple[str, ...]) -> Optional[dict]:
        cells = [by_surface.get(key) for key in keys]
        wins = sum(int((cell or {}).get("wins") or 0) for cell in cells)
        losses = sum(int((cell or {}).get("losses") or 0) for cell in cells)
        matches = wins + losses
        if matches <= 0:
            return None
        return {
            "wins": wins,
            "losses": losses,
            "matches": matches,
            "win_pct": round(100 * wins / matches, 1),
            "source": "rapidapi_perf_breakdown_aggregate",
        }

    result = {
        "indoor": _combine(("hard_indoor",)),
        "outdoor": _combine(("hard", "clay", "grass")),
    }
    return result if any(result.values()) else None


def compute_indoor_outdoor_stats(
    history: pd.DataFrame,
    player: str,
    *,
    competition_policy: Optional[dict] = None,
) -> Optional[dict]:
    """Performance indoor/outdoor with provenance on every selected match."""
    if history.empty:
        return None
    resolved = resolve_player_name(history, player)
    if resolved is None:
        return None
    player = resolved
    played = history[
        (history["winner_name"] == player) | (history["loser_name"] == player)
    ].copy()
    if played.empty:
        return None

    played["_venue_context"] = played.apply(
        lambda row: _row_indoor_outdoor_context(row), axis=1,
    )
    if played["_venue_context"].isna().all():
        relevant = [
            key for key in ("indoor", "Indoor", "Court", "court", "surface", "Surface")
            if key in played.columns
        ]
        print(
            f"[diag:indoor] {player}: colunas presentes {relevant}, "
            "mas nenhum valor interpretável"
        )
        return None
    result: dict = {}
    policy_active = bool((competition_policy or {}).get("active"))
    for key in ("indoor", "outdoor"):
        subset = played[played["_venue_context"] == key]
        result[key] = (
            None
            if subset.empty
            else competition_evidence.weighted_binary_record(
                subset.to_dict("records"),
                lambda row: row.get("winner_name") == player,
                active=policy_active,
                policy=competition_policy,
            )
        )
    return result if any(result.values()) else None

def _recent_match_surface_family(match: Mapping) -> Optional[str]:
    """Return the physical surface family declared by a recent-match row."""
    tournament = match.get("tournament")
    tournament = tournament if isinstance(tournament, Mapping) else {}
    for value in (
        match.get("surface"), match.get("court"),
        tournament.get("surface"), tournament.get("court"),
    ):
        family = _normalize_surface_family(value)
        if family:
            return family
    raw_court_id = match.get("courtId")
    if raw_court_id in (None, ""):
        raw_court_id = tournament.get("courtId")
    try:
        court_id = int(raw_court_id)
    except (TypeError, ValueError):
        return None
    return {1: "hard", 2: "clay", 3: "hard", 4: "carpet", 5: "grass"}.get(court_id)


def _surface_transition_from_records(
    records: list[dict], current_family: str, reference: datetime,
    recent_window_days: int, source: str,
) -> Optional[dict]:
    valid = [
        row for row in records
        if isinstance(row.get("date"), datetime) and row.get("family")
        and row["date"] < reference
    ]
    if not valid:
        return None
    valid.sort(key=lambda row: row["date"])
    cutoff = reference - timedelta(days=recent_window_days)
    recent = [row for row in valid if row["date"] >= cutoff]
    if not recent:
        recent = valid[-5:]

    counts = Counter(row["family"] for row in recent)
    if not counts:
        return None
    # Em empate, a superfície do jogo mais recente decide. Isto evita que a
    # ordenação alfabética transforme arbitrariamente um 1-1 numa transição.
    most_recent_family = recent[-1]["family"]
    dominant = max(
        counts,
        key=lambda family: (counts[family], family == most_recent_family),
    )
    on_current = [row for row in valid if row["family"] == current_family]
    days_since = None
    if on_current:
        days_since = int((reference - on_current[-1]["date"]).total_seconds() // 86400)
    recent_on_current = sum(row["family"] == current_family for row in recent)
    return {
        "em_transicao": bool(dominant != current_family and recent_on_current == 0),
        "piso_recente_dominante": dominant,
        "piso_atual": current_family,
        "dias_desde_ultimo_no_piso_atual": days_since,
        "jogos_recentes_no_piso_atual": recent_on_current,
        "jogos_recentes_total": len(recent),
        "source": source,
        "reference_time_utc": reference.isoformat(),
    }


def compute_surface_transition(
    history: pd.DataFrame, player: str, current_surface: str,
    recent_window_days: int = 35, *, before: Optional[datetime] = None,
    recent_matches: Optional[list] = None, player_id: object = None,
) -> Optional[dict]:
    """
    NOVO (22/08/2026, a pedido): efeito de MUDANÇA DE PISO. Um jogador que
    vem de várias semanas noutro piso (ex: época de terra batida) e entra
    agora num piso diferente (ex: relva) está em transição — um fator que
    nenhum outro capta. Devolve:
      - "em_transicao": True se os jogos recentes foram maioritariamente
        NOUTRA família de piso, diferente da de hoje
      - "piso_recente_dominante": a família onde jogou mais ultimamente
      - "dias_desde_ultimo_no_piso_atual": há quanto tempo não joga no piso
        de hoje (None se nunca, dentro do histórico disponível)
      - "jogos_recentes_no_piso_atual": quantos dos jogos recentes já foram
        no piso de hoje (0 = mudança fresca, sem rodagem)
    Usa primeiro os ``past-matches`` já recolhidos e cai para o histórico
    local. None apenas quando nenhuma das fontes tiver piso/data utilizáveis.
    """
    current_family = _normalize_surface_family(current_surface)
    if not current_family:
        return None
    reference = before or datetime.now(timezone.utc)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    else:
        reference = reference.astimezone(timezone.utc)

    recent_records: list[dict] = []
    for match in recent_matches or []:
        if not isinstance(match, Mapping):
            continue
        if player_id not in (None, ""):
            participants = {
                str(value) for value in (
                    match.get("player1Id"), match.get("player2Id")
                ) if value not in (None, "")
            }
            if str(player_id) not in participants:
                continue
        raw_date = match.get("date")
        try:
            played_at = datetime.fromisoformat(str(raw_date).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            continue
        if played_at.tzinfo is None:
            played_at = played_at.replace(tzinfo=timezone.utc)
        else:
            played_at = played_at.astimezone(timezone.utc)
        family = _recent_match_surface_family(match)
        if family:
            recent_records.append({"date": played_at, "family": family})
    recent_result = _surface_transition_from_records(
        recent_records, current_family, reference, recent_window_days,
        "rapidapi_player_past_matches",
    )
    if recent_result is not None:
        return recent_result

    required = {"winner_name", "loser_name", "surface", "tourney_date"}
    if history.empty or not required.issubset(history.columns):
        return None
    resolved = resolve_player_name(history, player)
    if resolved is None:
        return None
    played = history[
        (history["winner_name"] == resolved) | (history["loser_name"] == resolved)
    ].copy()
    local_records: list[dict] = []
    for row in played.to_dict("records"):
        parsed = pd.to_datetime(row.get("tourney_date"), format="%Y%m%d", errors="coerce")
        if pd.isna(parsed):
            continue
        played_at = parsed.to_pydatetime().replace(tzinfo=timezone.utc)
        family = _normalize_surface_family(row.get("surface"))
        if family:
            local_records.append({"date": played_at, "family": family})
    return _surface_transition_from_records(
        local_records, current_family, reference, recent_window_days,
        "local_match_history",
    )


def _enrich_exact_current_competition(
    records: list[dict], competition_context: Optional[dict],
) -> list[dict]:
    """Attach a factual current-tier signal to exact same-edition rows.

    O ficheiro ``ongoing`` pode publicar partidas do torneio atual antes de
    preencher ``tourney_level``. O fixture pré-live, porém, já traz o tier
    factual. Reutilizamos esse tier apenas quando nome normalizado e ano da
    edição coincidem exatamente (ou quando coincide o ID factual), sem fuzzy
    matching e sem alterar linhas de outras competições.
    """
    context = competition_context or {}
    tier = context.get("tier")
    edition_year = context.get("edition_year")
    context_name = competition_registry.normalize_exact_name(
        context.get("tournament_name")
    )
    context_id = context.get("tournament_id")
    context_id = str(context_id) if context_id not in (None, "") else None
    try:
        edition_year = int(edition_year)
    except (TypeError, ValueError):
        return records

    # Só um tier explicitamente autorizado pelo registry pode enriquecer a
    # linha. Um texto livre ou um tier desconhecido continua fail-closed.
    tier_classification = competition_registry.classify({
        "tier": tier,
        "edition_year": edition_year,
    })
    if tier_classification.get("classification") != "RANKING_ELIGIBLE":
        return records

    enriched: list[dict] = []
    for original in records:
        record = dict(original)
        row_id = next((
            record.get(key) for key in
            ("tournamentId", "tournament_id", "tourney_id")
            if record.get(key) not in (None, "")
        ), None)
        row_id = str(row_id) if row_id not in (None, "") else None
        row_name = competition_registry.normalize_exact_name(
            record.get("tourney_name")
            or record.get("tournament_name")
            or record.get("tournament")
        )
        raw_date = record.get("tourney_date") or record.get("date")
        date_text = str(raw_date or "").strip()
        if re.fullmatch(r"(?:19|20)\d{6}(?:\.0+)?", date_text):
            row_year = int(date_text[:4])
        else:
            year_match = re.search(
                r"(?<!\d)((?:19|20)\d{2})(?!\d)", date_text
            )
            row_year = int(year_match.group(1)) if year_match else None

        id_match = bool(context_id and row_id and context_id == row_id)
        exact_name_match = bool(
            context_name and row_name == context_name and row_year == edition_year
        )
        if id_match or exact_name_match:
            existing_tier = record.get("tier")
            if (
                existing_tier is None
                or pd.isna(existing_tier)
                or not str(existing_tier).strip()
            ):
                record["tier"] = tier
                record["_competition_identity_enrichment"] = {
                    "change_id": "CHANGE-2026-10-15-137",
                    "method": (
                        "exact_tournament_id"
                        if id_match else "exact_tournament_name_and_edition"
                    ),
                    "tournament_name": context.get("tournament_name"),
                    "tournament_id": context_id,
                    "edition_year": edition_year,
                    "tier": tier,
                }
        enriched.append(record)
    return enriched


def compute_recent_form(history: pd.DataFrame, player: str, n_matches: int,
                        window_days: Optional[int] = None, *,
                        competition_policy: Optional[dict] = None,
                        competition_context: Optional[dict] = None,
                        reference_date: Optional[datetime] = None) -> Optional[dict]:
    """Forma recente do jogador (qualquer piso). None se não há dados.

    CORREÇÃO (14/08/2026, a pedido): antes usava sempre os últimos
    n_matches jogos (contagem), o que podia significar 3 semanas para um
    jogador muito ativo ou 2-3 meses para um pouco ativo — não capta bem
    "como está a jogar ULTIMAMENTE". Com `window_days` definido, usa
    antes uma JANELA DE TEMPO (ex: últimos 45 dias); se houver poucos
    jogos nessa janela (jogador pouco ativo), cai para os últimos
    n_matches como rede de segurança, para nunca ficar sem dados.
    """
    if history.empty or "winner_name" not in history.columns:
        return None

    resolved = resolve_player_name(history, player)
    if resolved is None:
        return None
    player = resolved

    played = history[(history["winner_name"] == player) | (history["loser_name"] == player)].copy()
    if played.empty:
        return None

    if "tourney_date" in played.columns:
        # CORREÇÃO CRÍTICA (21/08/2026, log real — 3 jogos WTA rebentados
        # em produção): "tourney_date" pode ter tipos misturados (texto e
        # número) nalgumas linhas da fonte tennis-data.co.uk —
        # sort_values direto sobre a coluna bruta rebentava com TypeError
        # sempre que isso acontecia, derrubando a análise do jogo inteiro
        # (não só este fator). Ordena antes pela data já CONVERTIDA (mesma
        # conversão robusta já usada mais abaixo para a janela temporal) —
        # valores não interpretáveis viram NaT e ficam apenas no fim da
        # ordenação, nunca rebentam nada.
        played["_sort_date"] = pd.to_datetime(played["tourney_date"], format="%Y%m%d", errors="coerce")
        played = played.sort_values("_sort_date")

    if window_days is not None and "tourney_date" in played.columns:
        played["_date"] = pd.to_datetime(played["tourney_date"], format="%Y%m%d", errors="coerce")
        # A janela tem de ser relativa ao encontro analisado, não ao relógio
        # da máquina. Caso contrário, reconstruir o mesmo relatório dias mais
        # tarde altera silenciosamente a amostra e pode apagar jogos que eram
        # factualmente anteriores ao encontro.
        anchor = reference_date or datetime.now(timezone.utc)
        if anchor.tzinfo is not None:
            anchor = anchor.astimezone(timezone.utc).replace(tzinfo=None)
        cutoff = anchor - timedelta(days=window_days)
        janela = played[played["_date"] >= cutoff]
        if len(janela) >= max(3, n_matches // 3):  # amostra mínima na janela
            played = janela
        else:
            played = played.tail(n_matches)  # fallback: pouca atividade recente
    else:
        played = played.tail(n_matches)

    policy_active = bool((competition_policy or {}).get("active"))
    records = played.to_dict("records")
    if policy_active:
        records = _enrich_exact_current_competition(
            records, competition_context
        )
        original_records = records
        # Uma linha recente sem competição classificável continua excluída
        # (fail-closed), mas não deve apagar os restantes jogos ATP factuais
        # da janela. Este era o defeito observado em Mannarino–Rublev: 9 jogos
        # válidos deixavam de produzir forma recente por causa de 1 linha
        # unresolved. Não inferimos a competição nem atribuímos peso à linha.
        eligible_records = []
        unresolved_excluded = 0
        zero_weight_included = 0
        for record in records:
            classification = competition_evidence.classify_selected_match(
                record, competition_policy
            )
            weight = classification.get("weight")
            if weight is None:
                unresolved_excluded += 1
                continue
            if float(weight) <= 0:
                zero_weight_included += 1
            eligible_records.append(record)
        records = eligible_records
        if not records:
            # Se toda a janela for ambígua, preserva o contrato fail-closed
            # original (resultado presente, mas weighted_matches=None).
            return competition_evidence.weighted_binary_record(
                original_records,
                lambda row: row.get("winner_name") == player,
                active=True,
                policy=competition_policy,
            )
    result = competition_evidence.weighted_binary_record(
        records,
        lambda row: row.get("winner_name") == player,
        active=policy_active,
        policy=competition_policy,
    )
    evidence = result.get("competition_evidence") if result else None
    if evidence is not None and policy_active:
        evidence["selection_unresolved_excluded"] = unresolved_excluded
        evidence["selection_zero_weight_included"] = zero_weight_included
    return result


def compute_recent_quality_wins(
    history: pd.DataFrame,
    player: str,
    window_days: int = 90,
    *,
    competition_policy: Optional[dict] = None,
) -> Optional[dict]:
    """Score recent wins by opponent rank, with match-level team-event weights."""
    if history.empty or "tourney_date" not in history.columns:
        return None
    resolved = resolve_player_name(history, player)
    if resolved is None:
        return None
    player = resolved
    played = history[
        (history["winner_name"] == player) | (history["loser_name"] == player)
    ].copy()
    if played.empty:
        return None
    played["_date"] = pd.to_datetime(
        played["tourney_date"], format="%Y%m%d", errors="coerce"
    )
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(
        days=window_days
    )
    window = played[played["_date"] >= cutoff]
    if window.empty:
        return {
            "score": 0, "top10_wins": 0, "top20_wins": 0,
            "top50_wins": 0, "matches": 0,
        }

    def _points(row) -> int:
        if row.get("winner_name") != player:
            return 0
        rank = row.get("loser_rank")
        if pd.isna(rank):
            return 0
        try:
            rank = int(rank)
        except (TypeError, ValueError):
            return 0
        return 3 if rank <= 10 else 2 if rank <= 20 else 1 if rank <= 50 else 0

    wins = window[window["winner_name"] == player]
    ranks = (
        pd.to_numeric(wins["loser_rank"], errors="coerce").dropna()
        if "loser_rank" in wins.columns else pd.Series(dtype=float)
    )
    result = {
        "score": int(sum(_points(row) for row in window.to_dict("records"))),
        "top10_wins": int((ranks <= 10).sum()),
        "top20_wins": int((ranks <= 20).sum()),
        "top50_wins": int((ranks <= 50).sum()),
        "matches": len(window),
    }
    observations = competition_evidence.weighted_observations(
        window.to_dict("records"),
        active=bool((competition_policy or {}).get("active")),
        policy=competition_policy,
    )
    evidence = observations.get("competition_evidence")
    if evidence is not None:
        result["competition_evidence"] = evidence
        if evidence.get("eligible_for_performance") is True:
            result["weighted_score"] = round(
                sum(_points(row) * weight for row, weight in observations["records"]),
                3,
            )
            result["weighted_matches"] = evidence.get("weighted_matches")
        else:
            result["weighted_score"] = None
            result["weighted_matches"] = None
    return result

def compute_surface_stats(
    history: pd.DataFrame, player: str, *,
    competition_policy: Optional[dict] = None,
) -> Optional[dict]:
    """
    Devolve o perfil completo do jogador em CADA piso (Hard/Clay/Grass),
    não só no piso do jogo que está a ser analisado — para o Claude poder
    comparar especialização por piso (ex: muito forte em terra, fraco em
    relva). Cada piso vem com {'matches','wins','losses'} ou None se não
    houver jogos nesse piso.
    """
    if history.empty or "surface" not in history.columns:
        return None

    resolved = resolve_player_name(history, player)
    if resolved is None:
        return None
    player = resolved

    played = history[(history["winner_name"] == player) | (history["loser_name"] == player)]
    if played.empty:
        return None

    result: dict = {}
    for surface_name in SURFACES:
        subset = played[played["surface"].str.lower() == surface_name.lower()]
        if subset.empty:
            result[surface_name] = None
        else:
            result[surface_name] = competition_evidence.weighted_binary_record(
                subset.to_dict("records"),
                lambda row: row.get("winner_name") == player,
                active=bool((competition_policy or {}).get("active")),
                policy=competition_policy,
            )

    return result


def compute_fatigue(history: pd.DataFrame, player: str, match_date: datetime) -> Optional[dict]:
    """
    Sinal de fadiga mais rico do que só "jogos nos últimos N dias":
    - dias desde o último jogo
    - jogos nos últimos 3, 7 e 14 dias
    - minutos jogados nos últimos 7 dias (quando a fonte tiver a coluna)
    - sets jogados nos últimos 7 dias (estimado a partir da coluna 'score')

    Continua a ser uma aproximação (não é o calendário exato do torneio),
    mas mais informativo do que a versão anterior. Campos individuais
    podem ficar None se a fonte não tiver a coluna correspondente.
    """
    if history.empty or "tourney_date" not in history.columns:
        return None

    resolved = resolve_player_name(history, player)
    if resolved is None:
        return None
    player = resolved

    played = history[(history["winner_name"] == player) | (history["loser_name"] == player)].copy()
    if played.empty:
        return None

    played["tourney_date"] = pd.to_datetime(played["tourney_date"], format="%Y%m%d", errors="coerce")

    # O histórico (tourney_date) é tz-naive; a data do jogo (match_date)
    # vem tz-aware (UTC) do matchstat. Normalizamos para tz-naive antes de
    # comparar, senão o pandas recusa a comparação.
    match_date_naive = pd.Timestamp(match_date)
    if match_date_naive.tzinfo is not None:
        match_date_naive = match_date_naive.tz_localize(None)

    past_matches = played[played["tourney_date"] < match_date_naive]

    days_since_last_match = None
    if not past_matches.empty:
        last_date = past_matches["tourney_date"].max()
        if pd.notna(last_date):
            days_since_last_match = int((match_date_naive - last_date).days)

    result: dict = {"days_since_last_match": days_since_last_match}

    for window_days in (3, 7, 14):
        window_start = match_date_naive - pd.Timedelta(days=window_days)
        subset = played[(played["tourney_date"] >= window_start) & (played["tourney_date"] < match_date_naive)]
        result[f"matches_last_{window_days}d"] = len(subset)

    # Minutos e sets jogados nos últimos 7 dias (só se a fonte tiver as colunas)
    window_7d_start = match_date_naive - pd.Timedelta(days=7)
    subset_7d = played[(played["tourney_date"] >= window_7d_start) & (played["tourney_date"] < match_date_naive)]

    minutes_played_7d = None
    if "minutes" in subset_7d.columns and not subset_7d.empty:
        valid_minutes = pd.to_numeric(subset_7d["minutes"], errors="coerce").dropna()
        if not valid_minutes.empty:
            minutes_played_7d = int(valid_minutes.sum())
    result["minutes_played_last_7d"] = minutes_played_7d

    def _count_sets(score) -> int:
        if not isinstance(score, str) or not score.strip():
            return 0
        return len([tok for tok in score.split() if "-" in tok and any(ch.isdigit() for ch in tok)])

    sets_played_7d = None
    if "score" in subset_7d.columns and not subset_7d.empty:
        sets_played_7d = int(subset_7d["score"].apply(_count_sets).sum())
    result["sets_played_last_7d"] = sets_played_7d
    result["sets_last_7d"] = sets_played_7d  # alias (nome usado pelo motor)
    # Sets do ÚLTIMO jogo especificamente (para o motor detetar "jogo
    # longo recente" — auditoria 11/08/2026, mesmo campo em falta que na
    # versão api_recent).
    last_match_sets = None
    if not past_matches.empty and "score" in past_matches.columns:
        _last_idx = past_matches["tourney_date"].idxmax()
        last_match_sets = _count_sets(past_matches.loc[_last_idx, "score"])
    result["last_match_sets"] = last_match_sets
    # PARTE B (defensiva): o histórico (TennisMyLife/Sackmann) tem atraso
    # de dias — pode não incluir os jogos da 1ª/2ª ronda do próprio torneio
    # em curso. Se o "último jogo conhecido" for anterior ao início do
    # torneio deste jogo mas o jogo atual não for de 1ª ronda, é quase
    # certo que o jogador JÁ jogou nesta semana e o histórico não o tem.
    # Marcamos isso para o Claude não afirmar fadiga com base num dado
    # provavelmente errado. (A correção definitiva do valor vem da parte A,
    # via RapidAPI, quando disponível.)
    result["fatigue_data_maybe_stale"] = (
        days_since_last_match is not None and days_since_last_match > 20
    )

    return result


def _first_set_winner_is_match_winner(score) -> Optional[bool]:
    """
    Lê o primeiro set da coluna 'score' (ex: '6-4 3-6 6-2', sempre escrito
    da perspetiva de quem GANHOU o jogo). Devolve True se quem ganhou o
    jogo também ganhou o 1º set, False se perdeu o 1º set mas recuperou,
    None se não for possível interpretar (ex: 'W/O', formato inesperado).
    """
    if not isinstance(score, str) or not score.strip():
        return None
    first_set = score.strip().split()[0]
    first_set_clean = first_set.split("(")[0]  # remove tiebreak, ex: "7-6(4)" -> "7-6"
    parts = first_set_clean.split("-")
    if len(parts) != 2:
        return None
    try:
        winner_games, loser_games = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if winner_games == loser_games:
        return None
    return winner_games > loser_games


def _first_set_winner_from_cols(w1, l1) -> Optional[bool]:
    """Equivalente a _first_set_winner_is_match_winner, mas para o formato
    de colunas separadas por set (tennis-data.co.uk/WTA: W1/L1), em vez do
    score combinado (Sackmann/TennisMyLife/ATP). NOTA: W1/L1 é sempre do
    lado do vencedor do JOGO (mesma convenção do score combinado)."""
    if pd.isna(w1) or pd.isna(l1):
        return None
    try:
        w1, l1 = int(w1), int(l1)
    except (ValueError, TypeError):
        return None
    if w1 == l1:
        return None
    return w1 > l1


def _analyse_set1_comeback(
    history: pd.DataFrame,
    player: str,
    *,
    competition_policy: Optional[dict] = None,
) -> tuple[Optional[dict], dict]:
    """Compute first-set recovery from match rows with competition provenance."""
    diagnostics = {
        "player": player, "resolved_name": None, "matches": 0,
        "parseable_first_sets": 0, "best_of_values": [], "by_format": {},
    }
    if history.empty or "best_of" not in history.columns:
        diagnostics["reason"] = "historico_ou_best_of_indisponivel"
        return None, diagnostics
    usa_score = "score" in history.columns
    usa_w1l1 = {"W1", "L1"}.issubset(history.columns)
    if not usa_score and not usa_w1l1:
        diagnostics["reason"] = "resultado_por_set_indisponivel"
        return None, diagnostics
    resolved = resolve_player_name(history, player)
    if resolved is None:
        diagnostics["reason"] = "jogador_nao_resolvido"
        return None, diagnostics
    player = resolved
    diagnostics["resolved_name"] = resolved
    played = history[
        (history["winner_name"] == player) | (history["loser_name"] == player)
    ].copy()
    if played.empty:
        diagnostics["reason"] = "sem_jogos"
        return None, diagnostics
    diagnostics["matches"] = len(played)
    diagnostics["best_of_values"] = [
        str(value) for value in played["best_of"].dropna().unique()[:8]
    ]
    played["_best_of_normalized"] = pd.to_numeric(
        played["best_of"], errors="coerce"
    )
    active = bool((competition_policy or {}).get("active"))
    result: dict = {}
    for best_of, label in ((3, "bo3"), (5, "bo5")):
        subset = played[played["_best_of_normalized"] == best_of]
        lost_rows = []
        for _, row in subset.iterrows():
            set1_winner_is_match_winner = (
                _first_set_winner_is_match_winner(row.get("score"))
                if usa_score else None
            )
            if set1_winner_is_match_winner is None and usa_w1l1:
                set1_winner_is_match_winner = _first_set_winner_from_cols(
                    row.get("W1"), row.get("L1")
                )
            if set1_winner_is_match_winner is None:
                continue
            diagnostics["parseable_first_sets"] += 1
            is_match_winner = row.get("winner_name") == player
            player_lost_set1 = (
                (is_match_winner and not set1_winner_is_match_winner)
                or (not is_match_winner and set1_winner_is_match_winner)
            )
            if player_lost_set1:
                lost_rows.append(row.to_dict())
        raw_matches = len(lost_rows)
        raw_wins = sum(row.get("winner_name") == player for row in lost_rows)
        if raw_matches:
            cell = {
                "matches_lost_set1": raw_matches,
                "matches_lost_set1_won_overall": raw_wins,
                "comeback_rate_pct": round(100 * raw_wins / raw_matches, 1),
            }
            if active:
                weighted = competition_evidence.weighted_binary_record(
                    lost_rows,
                    lambda row: row.get("winner_name") == player,
                    active=True,
                    policy=competition_policy,
                )
                cell.update({
                    "raw_comeback_rate_pct": cell["comeback_rate_pct"],
                    "comeback_rate_pct": weighted.get("weighted_win_rate_pct"),
                    "weighted_matches_lost_set1": weighted.get("weighted_matches"),
                    "competition_evidence": weighted.get("competition_evidence"),
                })
            result[label] = cell
        else:
            result[label] = None
        diagnostics["by_format"][label] = {
            "rows": len(subset),
            "lost_first_set": raw_matches,
            "comebacks": raw_wins,
        }
    if result.get("bo3") is None and result.get("bo5") is None:
        diagnostics["reason"] = (
            "primeiro_set_ilegivel"
            if diagnostics["parseable_first_sets"] == 0
            else "sem_derrotas_no_primeiro_set"
        )
        return None, diagnostics
    diagnostics["reason"] = None
    return result, diagnostics


def _game_differential_from_score(score: object, winner_is_player: bool) -> Optional[int]:
    """Reconstrói uma margem só de scores completos convencionais.

    Retires, W/O, match tie-breaks e tokens parciais são deliberadamente N/D:
    uma margem reconstruída parcialmente não é uma métrica factual segura.
    """
    if not isinstance(score, str) or not score.strip():
        return None
    raw = score.upper().strip()
    if any(marker in raw for marker in ("RET", "W/O", " WO", "DEF", "ABD")):
        return None
    games_w = games_l = sets = 0
    for token in raw.split():
        match = re.fullmatch(r"(\d+)-(\d+)(?:\([^)]*\))?", token)
        if not match:
            return None
        left, right = int(match.group(1)), int(match.group(2))
        # 1-0 é normalmente super/match-tiebreak no dataset, não um set de games.
        if (left, right) == (1, 0) or max(left, right) < 6 or abs(left - right) < 2 and max(left, right) < 7:
            return None
        games_w += left; games_l += right; sets += 1
    if not sets:
        return None
    margin = games_w - games_l
    return margin if winner_is_player else -margin


def _game_differential_from_row(row: pd.Series, winner_is_player: bool) -> Optional[int]:
    """Lê score combinado ou colunas W1/L1 sem completar dados em falta."""
    score = row.get("score")
    if isinstance(score, str) and score.strip():
        return _game_differential_from_score(score, winner_is_player)

    try:
        best_of = int(float(row.get("best_of")))
    except (TypeError, ValueError):
        best_of = 3
    required_sets = 3 if best_of == 5 else 2
    games_w = games_l = parsed_sets = 0
    for number in range(1, 6):
        winner_games, loser_games = row.get(f"W{number}"), row.get(f"L{number}")
        # tennis-data.co.uk por vezes representa um set ausente por espaços/tab,
        # em vez de NaN. Um par vazio significa simplesmente que o jogo acabou
        # antes desse set; um lado vazio e o outro preenchido continua inválido.
        def _empty_set_value(value: object) -> bool:
            return pd.isna(value) or (isinstance(value, str) and not value.strip())

        winner_missing = _empty_set_value(winner_games)
        loser_missing = _empty_set_value(loser_games)
        if winner_missing and loser_missing:
            continue
        if winner_missing or loser_missing:
            return None
        try:
            left, right = int(float(winner_games)), int(float(loser_games))
        except (TypeError, ValueError):
            return None
        if (left, right) == (1, 0) or max(left, right) < 6 or (abs(left - right) < 2 and max(left, right) < 7):
            return None
        games_w += left
        games_l += right
        parsed_sets += 1
    if parsed_sets < required_sets:
        return None
    margin = games_w - games_l
    return margin if winner_is_player else -margin


def _history_player_masks(
    history: pd.DataFrame, player: str,
) -> tuple[Optional[str], pd.Series, pd.Series]:
    """Resolve um jogador sem perder variantes equivalentes do mesmo nome.

    ``resolve_player_name`` devolve uma grafia representativa. Usar depois essa
    string numa comparação literal excluía linhas como ``Alex de Minaur``
    quando o índice tinha escolhido ``Alex De Minaur``. As máscaras continuam
    conservadoras (igualdade após normalizar acentos, caixa e pontuação), mas
    incluem todas as grafias equivalentes presentes na fonte.
    """
    empty = pd.Series(False, index=history.index, dtype=bool)
    if history.empty or not {"winner_name", "loser_name"}.issubset(history.columns):
        return None, empty, empty
    resolved = resolve_player_name(history, player)
    if resolved is None:
        return None, empty, empty
    normalized = _normalize_name(resolved)
    winner_mask = history["winner_name"].fillna("").map(_normalize_name) == normalized
    loser_mask = history["loser_name"].fillna("").map(_normalize_name) == normalized
    return resolved, winner_mask, loser_mask


def _parse_history_date(value: object) -> Optional[str]:
    """Data YYYY-MM-DD para deduplicar fontes, sem inventar uma hora."""
    if value is None or pd.isna(value):
        return None
    raw = str(value).strip()
    if not raw:
        return None
    if re.fullmatch(r"\d{8}(?:\.0)?", raw):
        raw = raw[:8]
        return f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"
    try:
        return pd.Timestamp(raw).date().isoformat()
    except (TypeError, ValueError):
        return None


def _winner_oriented_score_key(score: object, *, reverse: bool = False) -> str:
    """Score estável visto do lado do vencedor, para cruzar duas fontes."""
    if not isinstance(score, str) or not score.strip():
        return ""
    parts = []
    for token in score.strip().split():
        parsed = re.fullmatch(r"(\d+)-(\d+)(\([^)]*\))?", token)
        if not parsed:
            return ""
        left, right = parsed.group(1), parsed.group(2)
        suffix = parsed.group(3) or ""
        parts.append(
            f"{right}-{left}{suffix}" if reverse else f"{left}-{right}{suffix}"
        )
    return " ".join(parts)


def _winner_oriented_score_key_from_row(row: pd.Series) -> str:
    score_key = _winner_oriented_score_key(row.get("score"))
    if score_key:
        return score_key
    parts = []
    for number in range(1, 6):
        left, right = row.get(f"W{number}"), row.get(f"L{number}")
        if pd.isna(left) and pd.isna(right):
            continue
        try:
            parts.append(f"{int(float(left))}-{int(float(right))}")
        except (TypeError, ValueError):
            return ""
    return " ".join(parts)


def _game_differential_from_recent_match(
    match: dict, player_id: int,
) -> Optional[tuple[int, bool, int]]:
    """Devolve ``(best_of, ganhou, margem)`` de um past-match completo.

    Na RapidAPI o ``result`` está orientado para player1/player2, não para o
    vencedor. O formato é inferido apenas quando o score completo o demonstra:
    duas vitórias em sets = BO3; três = BO5. RET/W/O e match tie-breaks ficam
    deliberadamente fora.
    """
    if not isinstance(match, dict):
        return None
    player1, player2 = match.get("player1Id"), match.get("player2Id")
    if player_id not in (player1, player2):
        return None
    result_type = str(match.get("result_type") or "").strip().casefold()
    score = str(match.get("result") or "").strip()
    upper = score.upper()
    if result_type and result_type != "completed":
        return None
    if not score or any(marker in upper for marker in ("RET", "W/O", " WO", "DEF", "ABD")):
        return None

    games1 = games2 = sets1 = sets2 = 0
    for token in score.split():
        parsed = re.fullmatch(r"(\d+)-(\d+)(?:\([^)]*\))?", token)
        if not parsed:
            return None
        left, right = int(parsed.group(1)), int(parsed.group(2))
        if ((left, right) == (1, 0) or max(left, right) < 6
                or (abs(left - right) < 2 and max(left, right) < 7)):
            return None
        games1 += left
        games2 += right
        sets1 += int(left > right)
        sets2 += int(right > left)

    raw_best_of = match.get("bestOf") or match.get("best_of") or match.get("bestOfSets")
    try:
        best_of = int(float(raw_best_of))
    except (TypeError, ValueError):
        winning_sets = max(sets1, sets2)
        best_of = 5 if winning_sets == 3 else 3 if winning_sets == 2 else 0
    if best_of not in (3, 5):
        return None
    required_sets = 3 if best_of == 5 else 2
    if max(sets1, sets2) != required_sets:
        return None

    winner_id = match.get("match_winner")
    score_winner_id = player1 if sets1 > sets2 else player2
    # A identidade do vencedor também protege contra scores/resultados ainda
    # incompletos apesar de o provider os ter marcado como completed.
    if winner_id not in (player1, player2) or winner_id != score_winner_id:
        return None
    won = winner_id == player_id
    margin_player1 = games1 - games2
    margin = margin_player1 if player_id == player1 else -margin_player1
    return best_of, won, margin


def _operational_competition_row_allowed(
    record: dict,
    competition_policy: Optional[dict],
    counters: dict[str, int],
) -> bool:
    """Keep only full-weight rows in operational handicap samples.

    Handicap cover counts are integer observations. A 0.5 competition
    coefficient cannot be represented honestly by duplicating or rounding a
    match, so partial-weight rows are excluded from this operational view.
    Unresolved and zero-weight rows also fail closed, while ordinary eligible
    matches remain usable instead of disabling the whole ATP sample.
    """
    if not bool((competition_policy or {}).get("active")):
        return True
    counters["raw_matches"] = counters.get("raw_matches", 0) + 1
    classified = competition_evidence.classify_selected_match(
        record, competition_policy
    )
    weight = classified.get("weight")
    if weight is None:
        counters["unresolved_excluded"] = (
            counters.get("unresolved_excluded", 0) + 1
        )
        return False
    if float(weight) != 1.0:
        key = (
            "partial_weight_excluded"
            if float(weight) > 0
            else "zero_weight_excluded"
        )
        counters[key] = counters.get(key, 0) + 1
        return False
    counters["full_weight_matches"] = counters.get("full_weight_matches", 0) + 1
    return True


def _operational_competition_evidence(
    competition_policy: Optional[dict], counters: dict[str, int]
) -> Optional[dict]:
    if not bool((competition_policy or {}).get("active")):
        return None
    metadata = competition_evidence.policy_metadata(competition_policy or {})
    usable = int(counters.get("full_weight_matches", 0))
    return {
        "version": metadata.get("version"),
        "config_hash": metadata.get("config_hash"),
        "status": "APPLIED" if usable else "BLOCKED",
        "eligible_for_performance": usable > 0,
        "operational_full_weight_only": True,
        **counters,
    }


def compute_game_differential_profile(
    history: pd.DataFrame,
    player: str,
    *,
    recent_matches: Optional[list] = None,
    player_id: Optional[int] = None,
    before: object = None,
    competition_policy: Optional[dict] = None,
) -> Optional[dict]:
    """Perfil descritivo de margem de games, separado por BO3/BO5.

    Não usa odds reconstruídas nem altera o Fenzobot; é exclusivamente
    contexto histórico factual para o relatório de handicap.
    """
    if (history.empty or "best_of" not in history.columns) and not recent_matches:
        return None
    has_set_columns = {"W1", "L1"}.issubset(history.columns)
    resolved, winner_mask, loser_mask = _history_player_masks(history, player)
    played = history.iloc[0:0].copy()
    if resolved is not None and ("score" in history.columns or has_set_columns):
        played = history[winner_mask | loser_mask].copy()
        played["_player_won"] = winner_mask[winner_mask | loser_mask].to_numpy()
        played["_bo"] = pd.to_numeric(played["best_of"], errors="coerce")

    observations: dict[tuple, tuple[int, bool, int, str]] = {}
    competition_counts: dict[str, int] = {}

    # A fonte recente tem IDs fortes e inclui imediatamente a ronda anterior.
    # Entra primeiro; o histórico longo só preenche o que ainda não existe.
    cutoff = None
    if before is not None:
        try:
            cutoff = pd.Timestamp(before)
            if cutoff.tzinfo is None:
                cutoff = cutoff.tz_localize("UTC")
            else:
                cutoff = cutoff.tz_convert("UTC")
        except (TypeError, ValueError):
            cutoff = None
    if recent_matches and player_id is not None:
        for match in recent_matches:
            if not isinstance(match, dict):
                continue
            raw_date = match.get("date")
            if cutoff is not None and raw_date:
                try:
                    observed = pd.Timestamp(raw_date)
                    observed = observed.tz_localize("UTC") if observed.tzinfo is None else observed.tz_convert("UTC")
                    if observed >= cutoff:
                        continue
                except (TypeError, ValueError):
                    continue
            parsed = _game_differential_from_recent_match(match, player_id)
            if parsed is None:
                continue
            if not _operational_competition_row_allowed(
                match, competition_policy, competition_counts
            ):
                continue
            bo, won, margin = parsed
            opponent = (
                (match.get("player2") or {}).get("name")
                if match.get("player1Id") == player_id
                else (match.get("player1") or {}).get("name")
            )
            parsed_date = _parse_history_date(raw_date)
            score_key = _winner_oriented_score_key(
                str(match.get("result") or ""),
                reverse=match.get("match_winner") == match.get("player2Id"),
            )
            key = (
                "match",
                parsed_date[:4] if parsed_date else "",
                _normalize_name(str(opponent or "")),
                score_key,
            )
            if not all(key[1:]):
                key = ("rapidapi", str(match.get("id") or match.get("matchId") or id(match)))
            observations[key] = (bo, won, margin, "recent_api")

    for _, row in played.iterrows():
        try:
            bo = int(float(row.get("_bo")))
        except (TypeError, ValueError):
            continue
        if bo not in (3, 5):
            continue
        won = bool(row.get("_player_won"))
        margin = _game_differential_from_row(row, won)
        if margin is None:
            continue
        if not _operational_competition_row_allowed(
            row.to_dict(), competition_policy, competition_counts
        ):
            continue
        opponent = row.get("loser_name") if won else row.get("winner_name")
        history_date = next(
            (
                value for value in (
                    row.get("tourney_date"), row.get("Date"), row.get("date")
                )
                if value is not None and not pd.isna(value) and str(value).strip()
            ),
            None,
        )
        parsed_date = _parse_history_date(history_date)
        key = (
            "match",
            parsed_date[:4] if parsed_date else "",
            _normalize_name(str(opponent or "")),
            _winner_oriented_score_key_from_row(row),
        )
        if not all(key[1:]):
            key = (
                "history",
                str(row.get("tourney_id") or ""),
                str(row.get("match_num") or ""),
                _normalize_name(str(opponent or "")),
                str(row.get("score") or ""),
            )
        observations.setdefault(key, (bo, won, margin, "history"))

    result = {}
    for bo, label in ((3, "bo3"), (5, "bo5")):
        wins, losses = [], []
        source_counts = {"history": 0, "recent_api": 0}
        for observed_bo, won, margin, source in observations.values():
            if observed_bo != bo:
                continue
            (wins if won else losses).append(margin)
            source_counts[source] += 1
        if not wins and not losses:
            continue
        def describe(values):
            if not values:
                return {"n": 0}
            ordered = sorted(values)
            return {"n": len(values), "mean": round(sum(values) / len(values), 2),
                    "median": float(pd.Series(values).median()),
                    "positive": sum(x > 0 for x in values), "zero": sum(x == 0 for x in values),
                    "negative": sum(x < 0 for x in values),
                    "margins": list(values),
                    "cover_ge": {str(n): sum(x >= n for x in values) for n in range(2, 8)}}
        result[label] = {
            "wins": describe(wins),
            "losses": describe(losses),
            "analyzable_matches": len(wins) + len(losses),
            "source_matches": source_counts,
        }
    if result:
        evidence = _operational_competition_evidence(
            competition_policy, competition_counts
        )
        if evidence is not None:
            result["competition_evidence"] = evidence
    return result or None


def compute_historical_moneyline_margins(
    history: pd.DataFrame,
    player: str,
    *,
    before: object = None,
    competition_policy: Optional[dict] = None,
) -> Optional[dict]:
    """Cruza odds históricas realmente presentes com margem factual.

    Aceita apenas pares de odds de vencedor/perdedor já existentes no dataset;
    não reconstrói preços nem produz pricing.
    """
    has_set_columns = {"W1", "L1"}.issubset(history.columns)
    if history.empty or ("score" not in history.columns and not has_set_columns):
        return None
    resolved, winner_mask, loser_mask = _history_player_masks(history, player)
    if resolved is None:
        return None
    pairs = [("B365W", "B365L"), ("AvgW", "AvgL"), ("PSW", "PSL")]
    cols = next((pair for pair in pairs if set(pair).issubset(history.columns)), None)
    if not cols:
        return None
    # Bandas curtas em torno das odds mais usuais. As bandas de underdog
    # permitem comparar, por exemplo, uma odd 2.20 com 2.10-2.30, em vez
    # de misturar todos os underdogs numa só percentagem.
    buckets = (
        (1.20, 1.25), (1.26, 1.30), (1.31, 1.40), (1.41, 1.50), (1.51, 1.60),
        (1.61, 1.80), (1.81, 2.00), (2.01, 2.09), (2.10, 2.30),
        (2.31, 2.60), (2.61, 3.00), (3.01, 3.50), (3.51, 4.50),
        (4.51, 6.00), (6.01, 10.00),
    )
    output = {
        f"{lo:.2f}-{hi:.2f}": {
            "n": 0, "wins": 0, "margins": [], "win_margins": [],
            "loss_margins": [], "by_format": {},
        }
        for lo, hi in buckets
    }
    underdog = {"n": 0, "wins": 0, "margins": [], "win_margins": [],
                "loss_margins": [], "by_format": {}}

    def append_observation(cell, won, margin, row):
        cell["n"] += 1; cell["wins"] += int(won); cell["margins"].append(margin)
        cell["win_margins" if won else "loss_margins"].append(margin)
        try:
            best_of = int(float(row.get("best_of")))
        except (TypeError, ValueError):
            best_of = None
        if best_of in (3, 5):
            format_cell = cell["by_format"].setdefault(
                f"bo{best_of}", {
                    "n": 0, "wins": 0, "margins": [], "win_margins": [],
                    "loss_margins": [],
                },
            )
            format_cell["n"] += 1
            format_cell["wins"] += int(won)
            format_cell["margins"].append(margin)
            format_cell["win_margins" if won else "loss_margins"].append(margin)

    competition_counts: dict[str, int] = {}
    cutoff_date = None
    if before is not None:
        try:
            cutoff_date = pd.Timestamp(before).date()
        except (TypeError, ValueError):
            cutoff_date = None
    for index, row in history.iterrows():
        won = bool(winner_mask.loc[index])
        lost = bool(loser_mask.loc[index])
        if not (won or lost):
            continue
        if cutoff_date is not None:
            history_date = next(
                (
                    row.get(key) for key in ("date", "tourney_date", "Date")
                    if row.get(key) is not None and not pd.isna(row.get(key))
                ),
                None,
            )
            parsed_date = _parse_history_date(history_date)
            if not parsed_date:
                continue
            try:
                if pd.Timestamp(parsed_date).date() >= cutoff_date:
                    continue
            except (TypeError, ValueError):
                continue
        try:
            odd = float(row.get(cols[0] if won else cols[1]))
        except (TypeError, ValueError):
            continue
        margin = _game_differential_from_row(row, won)
        if margin is None:
            continue
        if not _operational_competition_row_allowed(
            row.to_dict(), competition_policy, competition_counts
        ):
            continue
        if odd > 2.0:
            append_observation(underdog, won, margin, row)
        for lo, hi in buckets:
            if lo <= odd <= hi:
                cell = output[f"{lo:.2f}-{hi:.2f}"]
                append_observation(cell, won, margin, row)
                break

    def describe(cell):
        values = list(cell.get("margins") or [])
        n = int(cell.get("n") or 0)
        wins = int(cell.get("wins") or 0)
        return {
            "n": n,
            "wins": wins,
            "margins": values,
            "win_margins": list(cell.get("win_margins") or []),
            "loss_margins": list(cell.get("loss_margins") or []),
            "win_rate_pct": round(100 * wins / n, 1) if n else 0.0,
            "mean_game_diff": round(sum(values) / len(values), 2) if values else 0.0,
            "cover_ge": {str(threshold): sum(v >= threshold for v in values) for threshold in range(3, 8)},
        }

    result = {}
    for label, cell in output.items():
        if not cell["n"]:
            continue
        described = describe(cell)
        described["by_format"] = {
            fmt: describe(format_cell)
            for fmt, format_cell in cell.get("by_format", {}).items()
            if format_cell.get("n")
        }
        result[label] = described
    underdog_result = describe(underdog) if underdog["n"] else None
    if underdog_result:
        underdog_result["by_format"] = {
            fmt: describe(format_cell)
            for fmt, format_cell in underdog.get("by_format", {}).items()
            if format_cell.get("n")
        }
    if not (result or underdog_result):
        return None
    output_result = {
        "odds_columns": cols,
        "source": history.attrs.get("source"),
        "source_license": history.attrs.get("source_license"),
        "odds_basis": (
            "closing_preferred_opening_fallback"
            if cols == ("PSW", "PSL") and "odds_observation" in history.columns
            else "provider_pair"
        ),
        "buckets": result,
        "underdog": underdog_result,
    }
    evidence = _operational_competition_evidence(
        competition_policy, competition_counts
    )
    if evidence is not None:
        output_result["competition_evidence"] = evidence
    return output_result


def compute_game_margin_stats(history: pd.DataFrame, player: str) -> Optional[dict]:
    """
    NOVO (21/08/2026, a pedido): margem média de jogos (games) ganhos ou
    perdidos ao longo do confronto inteiro, separada por vitórias e
    derrotas — só melhor-de-3 sets. Serve para avaliar se um handicap
    negativo pode ser coberto mesmo perdendo o encontro (ex: perde
    6-4 6-7 4-6, mas a margem de jogos ao longo do confronto não foi tão
    negativa como o resultado final por sets sugere). Suporta as duas
    formas do histórico (score combinado ou W1/L1/W2/L2/W3/L3), mesma
    convenção já usada nas outras funções deste ficheiro: os números
    estão sempre do lado do VENCEDOR do jogo.
    """
    if history.empty or "best_of" not in history.columns:
        return None
    resolved, winner_mask, loser_mask = _history_player_masks(history, player)
    if resolved is None:
        return None
    best_of = pd.to_numeric(history["best_of"], errors="coerce")
    played_mask = (winner_mask | loser_mask) & (best_of == 3)
    played = history[played_mask].copy()
    played["_player_won"] = winner_mask[played_mask].to_numpy()
    if played.empty:
        return None

    usa_score = "score" in played.columns
    usa_w1l1 = {"W1", "L1"}.issubset(played.columns)
    if not usa_score and not usa_w1l1:
        return None

    margens_vitoria, margens_derrota = [], []

    for _, row in played.iterrows():
        is_match_winner = bool(row.get("_player_won"))
        games_jogador = games_adversario = 0
        valido = False

        if usa_score:
            score = row.get("score")
            if not isinstance(score, str) or not score.strip():
                continue
            upper = score.upper()
            if "RET" in upper or "W/O" in upper or "DEF" in upper:
                continue  # jogo não completado — não conta para a margem
            for token in score.strip().split():
                base = token.split("(")[0]
                parts = base.split("-")
                if len(parts) != 2:
                    continue
                try:
                    gw, gl = int(parts[0]), int(parts[1])
                except ValueError:
                    continue
                if is_match_winner:
                    games_jogador += gw
                    games_adversario += gl
                else:
                    games_jogador += gl
                    games_adversario += gw
                valido = True
        else:
            for wc, lc in (("W1", "L1"), ("W2", "L2"), ("W3", "L3")):
                gw, gl = row.get(wc), row.get(lc)
                if pd.isna(gw) or pd.isna(gl):
                    continue
                try:
                    gw, gl = int(gw), int(gl)
                except (ValueError, TypeError):
                    continue
                if is_match_winner:
                    games_jogador += gw
                    games_adversario += gl
                else:
                    games_jogador += gl
                    games_adversario += gw
                valido = True

        if not valido:
            continue
        margem = games_jogador - games_adversario
        (margens_vitoria if is_match_winner else margens_derrota).append(margem)

    if not margens_vitoria and not margens_derrota:
        return None

    result: dict = {}
    if margens_vitoria:
        result["media_margem_vitoria"] = round(sum(margens_vitoria) / len(margens_vitoria), 1)
        result["n_vitorias"] = len(margens_vitoria)
    if margens_derrota:
        result["media_margem_derrota"] = round(sum(margens_derrota) / len(margens_derrota), 1)
        result["n_derrotas"] = len(margens_derrota)
    return result


def compute_set1_comeback_stats(
    history: pd.DataFrame, player: str, *,
    competition_policy: Optional[dict] = None,
) -> Optional[dict]:
    """Estatística pública; aceita best_of numérico ou textual e dois esquemas de sets."""
    result, _ = _analyse_set1_comeback(
        history, player, competition_policy=competition_policy
    )
    return result


def compute_set1_comeback_with_diagnostics(
    history: pd.DataFrame, player: str, *,
    competition_policy: Optional[dict] = None,
) -> tuple[Optional[dict], dict]:
    """Calcula a estatística e o diagnóstico numa só passagem pelo histórico."""
    return _analyse_set1_comeback(
        history, player, competition_policy=competition_policy
    )


def diagnose_set1_comeback(history: pd.DataFrame, player: str) -> dict:
    """Diagnóstico estruturado para logs e avisos agregados de cobertura."""
    _, diagnostics = _analyse_set1_comeback(history, player)
    return diagnostics


# Limite de jogos históricos processados por jogadora na reconstrução via
# perfis (WTA) — evita picos de custo na primeira execução (cache vazio),
# quando cada adversária nova custa 1 pedido à RapidAPI. Com o tempo, a
# cache permanente (a mão nunca muda) faz o custo tender para zero.
MAX_JOGOS_RECONSTRUCAO_MAO = 80


def _hand_cache_path(tour: str, player_name: str):
    """Caminho da cache de mão por NOME normalizado — partilhado entre
    _get_cached_hand_by_name (consulta durante a análise) e
    warm_up_hand_cache (pré-aquecimento pelo ranking) para garantir que os
    DOIS escrevem/leem exatamente a mesma chave. Extraído para função
    própria de propósito — este projeto já teve vários bugs de chaves
    trocadas entre quem escreve e quem lê dados; partilhar a lógica evita
    reintroduzir o mesmo problema aqui.

    CORREÇÃO CRÍTICA (16/08/2026, log real): a cache de "não encontrada"
    nunca expira (a mão não muda) — mas isso significa que qualquer nome
    marcado como "não encontrado" ANTES de melhorarmos a lógica de
    correspondência (formato "Apelido I." -> ranking oficial) ficava
    PRESO nesse estado para sempre, mesmo depois da lógica melhorar.
    Confirmado no log: 0/80 adversárias resolvidas para TODAS as
    jogadoras WTA, incluindo casos óbvios (Swiatek, Sabalenka) que a
    lógica nova resolveria sem problema — só não chegavam lá porque a
    cache antiga "envenenada" respondia primeiro. O prefixo da cache
    mudou de "hand_by_name" para "hand_by_name_v2": invalida
    automaticamente todas as entradas antigas (ficam simplesmente por
    usar, sem precisar de as apagar à mão), e esta execução recomeça do
    zero com a lógica corrigida."""
    key = (_normalize_name(player_name) or "desconhecido").replace(" ", "_")
    tour_key = str(tour).strip().lower()
    return _PLAYER_CACHE_STORE.entity_path("hand_by_name_v2", tour_key, f"{key}.json")


def _read_cached_hand(tour: str, player_name: str) -> Optional[str]:
    """None = nunca foi tentado; "" = já tentado, sem perfil encontrado;
    "L"/"R" = mão conhecida. Ver _hand_cache_path."""
    try:
        return _PLAYER_CACHE_STORE.get_entry(
            _hand_cache_path(tour, player_name), "hand", max_age_hours=24 * 365 * 5)
    except (OSError, TypeError, ValueError):
        return None


def _write_cached_hand(tour: str, player_name: str, hand: Optional[str]) -> None:
    try:
        _PLAYER_CACHE_STORE.set_entry(
            _hand_cache_path(tour, player_name), "hand", hand or "",
            metadata={"tour": str(tour).strip().lower(), "name": player_name})
    except (OSError, TypeError, ValueError):
        pass


def fetch_player_profile_by_id(tour: str, player_id: int) -> Optional[dict]:
    """Endpoint /tennis/v2/{tour}/player/profile/{id} — perfil por ID
    (confirmado real, 13/08/2026: devolve corretamente jogador do tour
    pedido, com a mão em data.information.plays, mesmo formato que
    fetch_player_profile/compute_hand_from_profile já sabem ler). Ao
    contrário de fetch_player_profile (por nome), não precisa de
    resolver grafia — usado no pré-aquecimento a partir do ranking
    oficial, que já dá o ID diretamente."""
    tour_key = str(tour).strip().lower()
    cache_key = f"{tour_key}:{player_id}"
    cached = _PROFILE_CACHE.get(cache_key)
    if cached is not None:
        age = (datetime.now(timezone.utc) - cached["fetched_at"]).total_seconds() / 3600
        if age < 24 * 30:
            return cached["data"]
    if not RAPIDAPI_KEY:
        return None
    url = f"{RAPIDAPI_BASE}/{tour_key}/player/profile/{int(player_id)}"
    try:
        resp = _rapidapi_get(url)
        resp.raise_for_status()
        data = resp.json()
        _PROFILE_CACHE[cache_key] = {"fetched_at": datetime.now(timezone.utc), "data": data}
        return data
    except requests.RequestException as exc:
        print(f"[aviso] falha a obter profile por ID ({tour_key}, {player_id}): {exc}")
        return None


def warm_up_hand_cache(tour: str = "wta", top_n: int = 200) -> dict:
    """
    Pré-aquecimento da cache de mão (permanente) a partir do RANKING
    OFICIAL — em vez de esperar que cada adversária apareça organicamente
    num jogo (e só aí gastar o pedido), resolve de uma vez a mão das
    top_n jogadoras do ranking. Depois disto, a esmagadora maioria dos
    jogos WTA já tem a mão das duas jogadoras em cache ANTES do primeiro
    jogo ser analisado.

    Usa o ID do ranking oficial diretamente (fetch_player_profile_by_id)
    — não precisa de resolver nomes por grafia. Só WTA precisa disto (ATP
    já tem a mão embutida no histórico local, sem custo de API nenhum —
    ver compute_handedness_matchup_stats).

    Pensado para correr à parte do fluxo normal do bot (manual ou
    agendado, ex: semanal) — não faz parte de main.py. Respeita o
    circuit breaker (rapidapi_budget_exceeded) e para mais cedo se o
    orçamento acabar, devolvendo o que já conseguiu.
    """
    tour_key = str(tour).strip().lower()
    resumo = {"total_ranking": 0, "ja_em_cache": 0, "resolvidas_agora": 0,
              "sem_perfil": 0, "parou_por_orcamento": False}
    ranking = fetch_official_ranking(tour_key)
    if not ranking:
        print(f"[aviso] pré-aquecimento {tour_key}: ranking oficial indisponível.")
        return resumo

    # ordena por posição, do #1 para baixo, até top_n
    entradas = sorted(
        ((info.get("rank") or 9999, key, info.get("player_id"))
         for key, info in ranking.items() if info.get("player_id")),
        key=lambda t: t[0],
    )[:top_n]
    resumo["total_ranking"] = len(entradas)

    for _rank, normalized_key, player_id in entradas:
        if rapidapi_budget_exceeded():
            resumo["parou_por_orcamento"] = True
            print(f"[aviso] pré-aquecimento {tour_key}: orçamento RapidAPI esgotado, "
                  f"parado em {resumo['resolvidas_agora']} jogadoras novas.")
            break
        # já em cache? (reaproveita _hand_cache_path — a MESMA função usada
        # por _get_cached_hand_by_name — para garantir que as duas leem e
        # escrevem exatamente a mesma chave. BUG APANHADO EM TESTE
        # 13/08/2026: a primeira versão construía o caminho aqui à parte,
        # sem aplicar `.replace(" ", "_")` como _hand_cache_path faz —
        # a cache escrita aqui nunca era encontrada por quem a consultava
        # depois. Corrigido para usar sempre a função partilhada.
        path = _hand_cache_path(tour_key, normalized_key)
        try:
            existente = _PLAYER_CACHE_STORE.get_entry(path, "hand", max_age_hours=24 * 365 * 5)
        except (OSError, TypeError, ValueError):
            existente = None
        if existente is not None:
            resumo["ja_em_cache"] += 1
            continue
        profile = fetch_player_profile_by_id(tour_key, player_id)
        hand = compute_hand_from_profile(profile) if profile else None
        _write_cached_hand(tour_key, normalized_key, hand)
        if hand:
            resumo["resolvidas_agora"] += 1
        else:
            resumo["sem_perfil"] += 1

    print(f"[info] pré-aquecimento {tour_key}: {resumo['resolvidas_agora']} novas, "
          f"{resumo['ja_em_cache']} já em cache, {resumo['sem_perfil']} sem perfil "
          f"(de {resumo['total_ranking']} no ranking).")
    return resumo


def _match_abbreviated_name_to_ranking(name: str, ranking: dict) -> Optional[dict]:
    """
    NOVO (15/08/2026, log real): o histórico WTA (tennis-data.co.uk) grava
    os nomes em formato "Apelido Inicial." (ex: "Sabalenka A."), mas o
    ranking oficial (fetch_official_ranking) tem nomes completos
    ("Aryna Sabalenka") — sem esta ponte, qualquer adversária vinda do
    histórico nunca batia certo com o ranking, e a chamada por nome à
    RapidAPI falhava sempre (o endpoint não reconhece o formato abreviado).
    Procura por apelido + inicial do primeiro nome. Devolve a entrada do
    ranking (com "player_id") ou None.
    """
    if not ranking:
        return None
    normalized = _normalize_name(name)
    if normalized in ranking:
        return ranking[normalized]
    # CORREÇÃO (16/08/2026, log real): só tratava exatamente 2 palavras
    # ("Sabalenka A."), falhando sempre em apelidos compostos de 3+
    # palavras ("Bouzas Maneiro J."). Agora: a última palavra é sempre a
    # inicial, tudo antes é o apelido (pode ter várias palavras) — e o
    # mesmo do lado do nome completo (tudo depois da primeira palavra).
    partes_abrev = normalized.split()
    if len(partes_abrev) >= 2:
        inicial_abrev = partes_abrev[-1].rstrip(".")  # "a." -> "a" (_normalize_name não remove o ponto)
        if len(inicial_abrev) == 1:
            apelido_abrev = " ".join(partes_abrev[:-1])
            for chave_completa, info in ranking.items():
                partes_completa = chave_completa.split()
                if len(partes_completa) >= 2:
                    inicial_completo = partes_completa[0][0]
                    apelido_completo = " ".join(partes_completa[1:])
                    if apelido_completo == apelido_abrev and inicial_completo == inicial_abrev:
                        return info
    return None


# ===== NOVOS DADOS DO HUGO (16/08/2026) — RECONSTRUÍDOS a partir dos
# testes depois do conflito de fusão (ver nota em fetch_player_hand).
# Verificados um a um contra os números exatos dos testes antes de
# integrar — mas continuam a ser uma RECONSTRUÇÃO, não o código original
# dele; se o comportamento real diferir nalgum canto não coberto pelos
# testes, precisa de confirmação com ele.

_SURFACE_CODE_HUGO = {"hard": "1", "clay": "2", "hard_indoor": "3", "carpet": "4", "grass": "5"}


def compute_market_adjusted_form(matches: list, player_id) -> Optional[dict]:
    """
    Vitórias reais comparadas com vitórias esperadas a partir das odds
    históricas, com a margem da casa removida (probabilidades
    normalizadas para somarem 100% antes de comparar).
    """
    total_recent_matches = 0
    overall_wins = 0
    total = 0
    actual_wins = 0
    expected_wins = 0.0
    excluded_missing_odds = 0
    excluded_missing_odds_wins = 0
    for m in matches or []:
        p1, p2 = m.get("player1Id"), m.get("player2Id")
        if player_id not in (p1, p2):
            continue
        total_recent_matches += 1
        won = m.get("match_winner") == player_id
        if won:
            overall_wins += 1
        odd1, odd2 = m.get("odd1"), m.get("odd2")
        if odd1 is None or odd2 is None:
            excluded_missing_odds += 1
            excluded_missing_odds_wins += int(won)
            continue
        try:
            odd1, odd2 = float(odd1), float(odd2)
        except (TypeError, ValueError):
            excluded_missing_odds += 1
            excluded_missing_odds_wins += int(won)
            continue
        if odd1 <= 1 or odd2 <= 1:
            excluded_missing_odds += 1
            excluded_missing_odds_wins += int(won)
            continue
        prob1, prob2 = 1.0 / odd1, 1.0 / odd2
        overround = prob1 + prob2
        if overround <= 0:
            continue
        prob_player = (prob1 if p1 == player_id else prob2) / overround
        total += 1
        expected_wins += prob_player
        if won:
            actual_wins += 1
    if total_recent_matches == 0:
        return None
    return {
        # `matches` é mantido para compatibilidade com relatórios/caches
        # anteriores; representa apenas a subamostra com odds comparáveis.
        "matches": total,
        "odds_eligible_matches": total,
        "total_recent_matches": total_recent_matches,
        "actual_wins": actual_wins,
        "overall_wins": overall_wins,
        "excluded_missing_odds": excluded_missing_odds,
        "excluded_missing_odds_wins": excluded_missing_odds_wins,
        "coverage_pct": round(100 * total / total_recent_matches, 1),
        "expected_wins": round(expected_wins, 2) if total else None,
        "performance_vs_market": round(actual_wins - expected_wins, 2) if total else None,
        "sample_status": "robusto" if total >= 10 else "limitado",
    }


def compute_opposition_quality(stats: dict) -> Optional[dict]:
    """Ranking médio dos adversários enfrentados (qualidade da oposição)."""
    year_stats = (stats or {}).get("yearStats") or {}
    avg_rank = year_stats.get("avgOppRank")
    matches = year_stats.get("matchesPlayed")
    if avg_rank is None or matches is None:
        return None
    try:
        avg_rank = float(avg_rank)
        matches = int(matches)
    except (TypeError, ValueError):
        return None
    return {
        "avg_opponent_rank": avg_rank,
        "matches": matches,
        "sample_status": "robusto" if matches >= 10 else "limitado",
    }


def compute_recent_pressure_profile(stats: dict) -> Optional[dict]:
    """Percentagens de serviço/resposta recentes, sem combinar num score sintético."""
    recent = (stats or {}).get("recentStats") or {}
    if not recent:
        return None
    matches = (recent.get("playerStats") or {}).get("statMatchesPlayed")
    if matches is None:
        return None
    try:
        matches = int(matches)
    except (TypeError, ValueError):
        return None
    # A API devolve por vezes percentagens iguais a zero juntamente com
    # statMatchesPlayed=0. Esses zeros são sentinelas de ausência, não
    # desempenho observado, e não devem chegar ao relatório como 0% real.
    if matches <= 0:
        return None

    def _f(key):
        v = recent.get(key)
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    return {
        "matches": matches,
        "first_serve_won_pct": _f("firstServeWinPer"),
        "second_serve_won_pct": _f("secondServeWinPer"),
        "bp_saved_pct": _f("bpSavedPer"),
        "bp_converted_pct": _f("bpConvertedPer"),
        "opponent_first_serve_won_pct": _f("oppFirstServeWinPer"),
        "opponent_second_serve_won_pct": _f("oppSecondServeWinPer"),
        "sample_status": "robusto" if matches >= 10 else "limitado",
    }


def compute_surface_momentum(perf: dict, surface: str, year: int) -> Optional[dict]:
    """Compara o desempenho nos últimos 2 anos (este + anterior) neste piso
    com o registo de carreira no mesmo piso."""
    if not perf:
        return None
    surface_key = (surface or "").strip().lower()
    by_surface = (perf.get("by_surface") or {}).get(surface_key)
    if not by_surface or by_surface.get("win_pct") is None:
        return None
    career_win_pct = by_surface["win_pct"]
    codigo = _SURFACE_CODE_HUGO.get(surface_key)
    by_year = perf.get("by_year") or {}
    wins = losses = 0
    anos_usados = []
    for y in (year - 1, year):
        year_data = by_year.get(str(y))
        if not year_data:
            continue
        court_data = (year_data.get("court") or {}).get(codigo) if codigo else None
        if not court_data:
            continue
        wins += court_data.get("aw", 0) or 0
        losses += court_data.get("al", 0) or 0
        anos_usados.append(y)
    total = wins + losses
    if total == 0:
        return None
    recent_win_pct = round(100 * wins / total, 1)
    return {
        "recent_win_pct": recent_win_pct,
        "delta_pp": round(recent_win_pct - career_win_pct, 1),
        "years": sorted(anos_usados),
        "sample_status": "robusto" if total >= 10 else "limitado",
    }


def fetch_player_hand(tour: str, player_id, player_name: str) -> Optional[str]:
    """
    Mão do jogador (L/R) — prioriza o ID quando já o temos (ex: vindo do
    ranking oficial, que já dá o ID diretamente), evitando toda a
    tradução/correspondência de nomes que _get_cached_hand_by_name precisa
    quando só tem o nome (possivelmente abreviado). Cache PERMANENTE por
    NOME (a mão nunca muda), partilhada com _get_cached_hand_by_name via
    _hand_cache_path — as duas lêem/escrevem a mesma entrada.

    RECONSTRUÍDO (16/08/2026) a partir dos testes de
    test_player_persistent_cache.py, depois de um conflito de fusão ter
    substituído este ficheiro por uma versão sem esta função (ver nota em
    _hand_cache_path sobre o mesmo incidente).
    """
    cached = _read_cached_hand(tour, player_name)
    if cached is not None:
        return cached or None
    if not RAPIDAPI_KEY or rapidapi_budget_exceeded():
        return None
    profile = fetch_player_profile_by_id(tour, player_id)
    hand = compute_hand_from_profile(profile) if profile else None
    _write_cached_hand(tour, player_name, hand)
    return hand


def infer_player_hand_from_history(
    history: pd.DataFrame, player_name: str,
) -> Optional[str]:
    """Recover a player's own hand from match-level historical columns.

    The provider profile is still the primary source.  This fallback is only
    used when that profile is unavailable and the local history contains an
    unambiguous L/R observation for the selected player.  A contradictory
    history fails closed instead of guessing.
    """
    required = {"winner_name", "loser_name", "winner_hand", "loser_hand"}
    if history.empty or not required.issubset(history.columns):
        return None
    resolved = resolve_player_name(history, player_name)
    if resolved is None:
        return None
    played = history[
        (history["winner_name"] == resolved)
        | (history["loser_name"] == resolved)
    ]
    observed: set[str] = set()
    for _, row in played.iterrows():
        raw = (
            row.get("winner_hand")
            if row.get("winner_name") == resolved
            else row.get("loser_hand")
        )
        if raw is None or pd.isna(raw):
            continue
        hand = str(raw).strip().upper()
        if hand in {"L", "R"}:
            observed.add(hand)
    return next(iter(observed)) if len(observed) == 1 else None


def _get_cached_hand_by_name(tour: str, player_name: str) -> Optional[str]:
    """Mão do jogador (L/R) com CACHE PERMANENTE por nome — a mão nunca
    muda ao longo da carreira, ao contrário de estatísticas dinâmicas, por
    isso esta cache não expira (max_age_hours muito alto). Usa
    fetch_player_profile (já existente, funciona por NOME, não precisa de
    ID) só na primeira vez que um nome aparece; depois fica gravado para
    sempre — o custo desta função tende a zero à medida que o circuito vai
    sendo coberto (inclusive pelo pré-aquecimento, ver warm_up_hand_cache).
    Também grava "não encontrada" (string vazia) para não repetir pedidos
    a nomes sem perfil disponível.

    CORREÇÃO (15/08/2026, log real): confirmado que a reconstrução WTA
    falhava 100% das vezes — o nome do adversário vem do histórico local
    em formato abreviado ("Sabalenka A."), que a RapidAPI não reconhece
    por nome. Agora tenta primeiro traduzir esse formato para o nome
    completo via ranking oficial (que tem ID), e só cai para a busca por
    nome se isso falhar (ex: jogadora fora do ranking carregado)."""
    cached = _read_cached_hand(tour, player_name)
    if cached is not None:
        return cached or None
    if not RAPIDAPI_KEY or rapidapi_budget_exceeded():
        return None

    hand = None
    ranking = fetch_official_ranking(tour)
    match = _match_abbreviated_name_to_ranking(player_name, ranking) if ranking else None
    if match and match.get("player_id"):
        profile = fetch_player_profile_by_id(tour, match["player_id"])
        hand = compute_hand_from_profile(profile) if profile else None

    if hand is None:
        profile = fetch_player_profile(player_name)
        hand = compute_hand_from_profile(profile) if profile else None

    _write_cached_hand(tour, player_name, hand)
    return hand


def compute_handedness_matchup_stats_via_profiles(
    history: pd.DataFrame, player: str, tour: str, *,
    competition_policy: Optional[dict] = None,
) -> Optional[dict]:
    """Reconstruct handedness splits from selected match rows and cached profiles."""
    if history.empty:
        return None
    resolved = resolve_player_name(history, player)
    if resolved is None:
        return None
    played = history[
        (history["winner_name"] == resolved) | (history["loser_name"] == resolved)
    ].copy()
    if played.empty:
        return None
    if "tourney_date" in played.columns:
        played["_sort_date"] = pd.to_datetime(
            played["tourney_date"], format="%Y%m%d", errors="coerce"
        )
        played = played.sort_values("_sort_date", ascending=False)
    played = played.head(MAX_JOGOS_RECONSTRUCAO_MAO)
    weighted = competition_evidence.weighted_observations(
        played.to_dict("records"),
        active=bool((competition_policy or {}).get("active")),
        policy=competition_policy,
    )
    evidence = weighted.get("competition_evidence")
    if evidence is not None and evidence.get("eligible_for_performance") is not True:
        return {"competition_evidence": evidence}
    selected = [(row, weight) for row, weight in weighted["records"] if weight > 0]
    tally = {"L": {"wins": 0.0, "matches": 0.0}, "R": {"wins": 0.0, "matches": 0.0}}
    attempted = resolved_count = 0
    for row, weight in selected:
        if rapidapi_budget_exceeded():
            break
        opponent = row.get("loser_name") if row.get("winner_name") == resolved else row.get("winner_name")
        attempted += 1
        hand = _get_cached_hand_by_name(tour, opponent)
        if hand not in ("L", "R"):
            continue
        resolved_count += 1
        tally[hand]["matches"] += weight
        if row.get("winner_name") == resolved:
            tally[hand]["wins"] += weight
    if attempted and not resolved_count:
        print(f"[diag:mao-detalhe] {player} ({tour}): {attempted} adversários tentados, 0 resolvidos")
    result: dict = {}
    for hand_code, label in (("L", "vs_left_handed"), ("R", "vs_right_handed")):
        matches = tally[hand_code]["matches"]
        result[label] = (
            {
                "matches": matches,
                "wins": tally[hand_code]["wins"],
                "losses": matches - tally[hand_code]["wins"],
                "eligible_matches": matches,
                "weighted_matches": matches,
                "weighted_wins": tally[hand_code]["wins"],
                "weighted_losses": matches - tally[hand_code]["wins"],
                "weighted_win_rate_pct": round(
                    100.0 * tally[hand_code]["wins"] / matches, 1
                ),
                **({"competition_evidence": evidence} if evidence is not None else {}),
            }
            if matches > 0 else None
        )
    result["profile_resolution"] = {
        "selected_rows": len(selected),
        "attempted_profiles": attempted,
        "resolved_profiles": resolved_count,
        "unresolved_profiles": attempted - resolved_count,
    }
    if evidence is not None:
        result["competition_evidence"] = evidence
    if result.get("vs_left_handed") is None and result.get("vs_right_handed") is None:
        return {"competition_evidence": evidence} if evidence is not None else None
    return result


def compute_handedness_matchup_stats(
    history: pd.DataFrame, player: str, tour: Optional[str] = None, *,
    competition_policy: Optional[dict] = None,
) -> Optional[dict]:
    """Win rate against each opponent hand, reconstructed at match level."""
    required_cols = {"winner_hand", "loser_hand"}
    if history.empty or not required_cols.issubset(history.columns):
        if tour:
            return compute_handedness_matchup_stats_via_profiles(
                history, player, tour, competition_policy=competition_policy
            )
        return None
    resolved = resolve_player_name(history, player)
    if resolved is None:
        return None
    player = resolved
    played = history[
        (history["winner_name"] == player) | (history["loser_name"] == player)
    ].copy()
    if played.empty:
        return None
    played["_opponent_hand"] = played.apply(
        lambda row: row["loser_hand"] if row["winner_name"] == player else row["winner_hand"],
        axis=1,
    )
    active = bool((competition_policy or {}).get("active"))
    result: dict = {}
    for hand_code, label in (("L", "vs_left_handed"), ("R", "vs_right_handed")):
        subset = played[played["_opponent_hand"] == hand_code]
        result[label] = (
            None
            if subset.empty
            else competition_evidence.weighted_binary_record(
                subset.to_dict("records"),
                lambda row: row.get("winner_name") == player,
                active=active,
                policy=competition_policy,
            )
        )
    if result.get("vs_left_handed") is None and result.get("vs_right_handed") is None:
        return None
    return result


def compute_return_from_layoff_stats(history: pd.DataFrame, player: str, threshold_days: int = 60) -> Optional[dict]:
    """
    Como o jogador se sai historicamente no PRIMEIRO jogo depois de uma
    paragem longa (>= threshold_days). Alguns jogadores voltam fortes,
    outros precisam de 1-2 jogos para "aquecer". Diretamente relevante
    quando vemos um jogador a regressar de um hiato (ex: Alcaraz hoje).
    """
    if history.empty or "tourney_date" not in history.columns:
        return None

    resolved = resolve_player_name(history, player)
    if resolved is None:
        return None
    player = resolved

    played = history[(history["winner_name"] == player) | (history["loser_name"] == player)].copy()
    if played.empty:
        return None

    played["tourney_date"] = pd.to_datetime(played["tourney_date"], format="%Y%m%d", errors="coerce")
    played = played.dropna(subset=["tourney_date"]).sort_values("tourney_date").reset_index(drop=True)
    if len(played) < 2:
        return None

    return_matches = 0
    return_wins = 0
    for i in range(1, len(played)):
        gap_days = (played.loc[i, "tourney_date"] - played.loc[i - 1, "tourney_date"]).days
        if gap_days >= threshold_days:
            return_matches += 1
            if played.loc[i, "winner_name"] == player:
                return_wins += 1

    if return_matches == 0:
        return None
    return {
        "threshold_days": threshold_days,
        "matches_after_layoff": return_matches,
        "wins_after_layoff": return_wins,
        "win_rate_pct": round(100 * return_wins / return_matches, 1),
    }


def _count_completed_sets(score) -> int:
    """
    Conta quantos sets têm resultado válido na coluna 'score'.
    B4 da auditoria (28/07/2026): jogos terminados em RET/W-O/DEF contam
    como 0 — "6-4 3-6 2-1 RET" NÃO é um encontro que completou 3 sets, e
    contá-lo distorcia a estatística de set decisivo.
    """
    if not isinstance(score, str) or not score.strip():
        return 0
    upper = score.upper()
    if "RET" in upper or "W/O" in upper or "DEF" in upper or "WO" == upper.strip():
        return 0
    count = 0
    for token in score.strip().split():
        clean = token.split("(")[0]
        parts = clean.split("-")
        if len(parts) == 2 and all(p.strip().isdigit() for p in parts):
            count += 1
    return count


def compute_deciding_set_stats(
    history: pd.DataFrame, player: str, *,
    competition_policy: Optional[dict] = None,
) -> Optional[dict]:
    """Performance in deciding sets, reconstructed from match-level rows."""
    required_cols = {"score", "best_of"}
    if history.empty or not required_cols.issubset(history.columns):
        return None
    resolved = resolve_player_name(history, player)
    if resolved is None:
        return None
    player = resolved
    played = history[
        (history["winner_name"] == player) | (history["loser_name"] == player)
    ].copy()
    if played.empty:
        return None
    played["_best_of_normalized"] = pd.to_numeric(
        played["best_of"], errors="coerce"
    )
    active = bool((competition_policy or {}).get("active"))
    result: dict = {}
    for best_of, label in ((3, "bo3"), (5, "bo5")):
        rows = [
            row.to_dict()
            for _, row in played[played["_best_of_normalized"] == best_of].iterrows()
            if _count_completed_sets(row.get("score")) == best_of
        ]
        if not rows:
            result[label] = None
            continue
        record = competition_evidence.weighted_binary_record(
            rows,
            lambda row: row.get("winner_name") == player,
            active=active,
            policy=competition_policy,
        )
        rate, sample = competition_evidence.record_rate(record)
        result[label] = {
            **record,
            "matches_went_the_distance": record["matches"],
            "win_rate_pct": rate,
            "decision_sample": sample,
        }
    if result.get("bo3") is None and result.get("bo5") is None:
        return None
    return result


def compute_tiebreak_stats(
    history: pd.DataFrame, player: str, *,
    competition_policy: Optional[dict] = None,
) -> Optional[dict]:
    """Tie-break record with every set linked to its source match."""
    if history.empty:
        return None
    resolved = resolve_player_name(history, player)
    if resolved is None:
        return None
    player = resolved
    played = history[
        (history["winner_name"] == player) | (history["loser_name"] == player)
    ]
    if played.empty:
        return None
    observations = []
    for _, row in played.iterrows():
        is_winner = row.get("winner_name") == player
        set_pairs = []
        score = row.get("score")
        if isinstance(score, str):
            for token in score.strip().split():
                parts = token.split("(")[0].split("-")
                if len(parts) == 2:
                    try:
                        set_pairs.append((int(parts[0]), int(parts[1])))
                    except ValueError:
                        pass
        elif {"W1", "L1", "W2", "L2", "W3", "L3"}.issubset(played.columns):
            for wc, lc in (("W1", "L1"), ("W2", "L2"), ("W3", "L3")):
                try:
                    if not pd.isna(row.get(wc)) and not pd.isna(row.get(lc)):
                        set_pairs.append((int(row.get(wc)), int(row.get(lc))))
                except (ValueError, TypeError):
                    pass
        for games_winner, games_loser in set_pairs:
            if {games_winner, games_loser} != {6, 7}:
                continue
            won_tiebreak = is_winner == (games_winner == 7)
            observations.append({**row.to_dict(), "_won_tiebreak": won_tiebreak})
    if not observations:
        return None
    return competition_evidence.weighted_binary_record(
        observations,
        lambda row: bool(row.get("_won_tiebreak")),
        active=bool((competition_policy or {}).get("active")),
        policy=competition_policy,
    )


def compute_seasonal_form(
    history: pd.DataFrame,
    player: str,
    reference_date: Optional[datetime] = None,
    *,
    competition_policy: Optional[dict] = None,
) -> Optional[dict]:
    """Historical performance around the same calendar period, match-weighted."""
    if history.empty or "tourney_date" not in history.columns:
        return None
    resolved = resolve_player_name(history, player)
    if resolved is None:
        return None
    player = resolved
    played = history[
        (history["winner_name"] == player) | (history["loser_name"] == player)
    ].copy()
    if played.empty:
        return None
    played["_date"] = pd.to_datetime(
        played["tourney_date"], format="%Y%m%d", errors="coerce"
    )
    played = played.dropna(subset=["_date"])
    if played.empty:
        return None
    ref = reference_date or datetime.now(timezone.utc).replace(tzinfo=None)
    ref_doy = ref.timetuple().tm_yday

    def _in_window(value, width):
        difference = abs(value.timetuple().tm_yday - ref_doy)
        return min(difference, 365 - difference) <= width

    subset = played.iloc[0:0]
    for width in (21, 35, 50):
        candidate = played[played["_date"].apply(lambda value: _in_window(value, width))]
        candidate = candidate[candidate["_date"].dt.year < ref.year]
        subset = candidate
        if len(candidate) >= 5:
            break
    if subset.empty:
        return None
    return competition_evidence.weighted_binary_record(
        subset.to_dict("records"),
        lambda row: row.get("winner_name") == player,
        active=bool((competition_policy or {}).get("active")),
        policy=competition_policy,
    )

def compute_ranking_evolution(history: pd.DataFrame, player: str,
                              current_points: Optional[float],
                              reference_date: Optional[datetime] = None) -> Optional[dict]:
    """
    NOVO (14/08/2026, a pedido): evolução do ranking em PONTOS (não
    posição) nos últimos 6 e 12 meses — comparar posições não é linear
    (subir de #2 para #1 é um salto de qualidade muito maior do que subir
    de #100 para #80; os pontos captam isso, a posição não). Usa
    winner_rank_points/loser_rank_points do histórico local (o ranking do
    jogador NA ALTURA de cada jogo passado) para encontrar o valor mais
    próximo de há 6 e 12 meses, e compara com os pontos ATUAIS (do
    ranking oficial ao vivo, passado como `current_points`).
    """
    if not current_points or history.empty or "tourney_date" not in history.columns:
        return None
    resolved = resolve_player_name(history, player)
    if resolved is None:
        return None
    player = resolved
    played = history[(history["winner_name"] == player) | (history["loser_name"] == player)].copy()
    if played.empty:
        return None
    played["_date"] = pd.to_datetime(played["tourney_date"], format="%Y%m%d", errors="coerce")
    played = played.dropna(subset=["_date"])
    if played.empty:
        return None

    def _points_at(row):
        return row["winner_rank_points"] if row["winner_name"] == player else row["loser_rank_points"]

    if "winner_rank_points" not in played.columns or "loser_rank_points" not in played.columns:
        return None
    played["_points"] = pd.to_numeric(played.apply(_points_at, axis=1), errors="coerce")
    played = played.dropna(subset=["_points"])
    if played.empty:
        return None

    ref = reference_date or datetime.now(timezone.utc).replace(tzinfo=None)
    if getattr(ref, "tzinfo", None) is not None:
        ref = ref.astimezone(timezone.utc).replace(tzinfo=None)
    # O histórico pode conter jogos posteriores quando esta função é usada em
    # replay. Nunca permitir que uma observação futura escolha a âncora.
    played = played[played["_date"] < ref]
    if played.empty:
        return None

    def _pontos_ha(dias, tolerancia_dias):
        alvo = ref - timedelta(days=dias)
        diffs = (played["_date"] - alvo).abs()
        idx = diffs.idxmin()
        distancia = int(diffs.loc[idx].days)
        if distancia > tolerancia_dias:
            return None
        return {
            "points": float(played.loc[idx, "_points"]),
            "observed_at": played.loc[idx, "_date"].date().isoformat(),
            "anchor_offset_days": distancia,
            "tolerance_days": tolerancia_dias,
        }

    observacao_6m = _pontos_ha(182, 60)
    observacao_12m = _pontos_ha(365, 90)
    if observacao_6m is None and observacao_12m is None:
        return None

    pontos_6m = observacao_6m["points"] if observacao_6m else None
    pontos_12m = observacao_12m["points"] if observacao_12m else None
    result = {
        "current": current_points,
        "points_6m_ago": pontos_6m,
        "points_12m_ago": pontos_12m,
        "observations": {
            "6m": observacao_6m,
            "12m": observacao_12m,
        },
        "source": "historical_match_ranking_points",
        "resolved_player_name": player,
    }
    if pontos_6m and pontos_6m > 0:
        result["change_6m_pct"] = round(100 * (current_points - pontos_6m) / pontos_6m, 1)
    if pontos_12m and pontos_12m > 0:
        result["change_12m_pct"] = round(100 * (current_points - pontos_12m) / pontos_12m, 1)
    return result


# ===== VELOCIDADE DO PISO (Court Pace Index) — 14/08/2026, a pedido =====
#
# Fonte: courtspeed.com (Court Pace Index, Hawk-Eye, 2012-2026). Cobertura
# CONFIRMADA limitada a Grand Slams + Masters 1000 + ATP Finals — sem WTA
# dedicado, sem ATP 250/500 (ver investigação 14/08/2026). A folha de
# cálculo subjacente ("The Racquet ATP Court Speed Database") só é
# gratuita para LEITURA na página pública do site — a exportação em massa
# é paga (subscrição). Por isso esta tabela é MANTIDA MANUALMENTE — os
# valores abaixo são os publicamente visíveis em courtspeed.com/hard a
# 14/08/2026 (piso duro; terra batida e relva têm páginas próprias,
# ainda por acrescentar aqui). Atualizar de vez em quando copiando do site.
#
# Categorias oficiais do CPI (courtspeed.com): <30 lento, 30-34
# médio-lento, 35-39 médio, 40-44 médio-rápido, >44 rápido.
#
# Esta estrutura é o registo versionado de evidência CPI do Fenzobot: cada
# valor é rastreável à fonte pública. Eventos fora dessa cobertura podem agora
# receber um perfil empírico separado, explicitamente rotulado e calculado
# apenas com partidas anteriores. A velocidade só pode pesar no índice quando
# os DOIS jogadores tiverem pelo menos esta amostra comparável.
COURT_PACE_SOURCE = "courtspeed_cpi"
COURT_PACE_SOURCE_URL = "https://courtspeed.com/"
COURT_PACE_MIN_MATCHES = 10
COURT_PACE_EMPIRICAL_SOURCE = "event_pace_composite_v2"
COURT_PACE_EMPIRICAL_MIN_MATCHES = 12
COURT_PACE_EMPIRICAL_MIN_REFERENCE_EVENTS = 12
COURT_PACE_EMPIRICAL_WEIGHTS = {
    "hold_rate": 0.35,
    "service_points_won_rate": 0.30,
    "ace_rate": 0.20,
    "tiebreak_set_rate": 0.15,
}
_COURT_PACE_PROFILE_CACHE: dict[tuple, dict] = {}
_COURT_PACE_PROFILE_CACHE_LOCK = threading.RLock()
COURT_PACE_INDEX: dict = {
    "indian wells": {2016: 30, 2017: 27.4, 2018: 27.9, 2019: 32.1, 2021: 32,
                      2023: 35.4, 2024: 36.9, 2025: 30.9, 2026: 39.3},
    "miami": {2013: 31.5, 2014: 29.8, 2015: 31.2, 2016: 33.1, 2017: 33.8,
              2018: 30.4, 2019: 36.5, 2023: 40.6, 2024: 35.5, 2025: 40.7, 2026: 39.2},
    "canadian open": {2016: 35.2, 2017: 36.3, 2018: 28.8, 2019: 42.8, 2021: 42.4,
                       2022: 39.5, 2023: 41.2, 2024: 37.8, 2025: 44.6, 2026: 35.4},
    "cincinnati": {2016: 35.1, 2017: 33.6, 2018: 31.6, 2019: 37.4, 2021: 43,
                    2022: 38.6, 2023: 33.2, 2024: 42.5, 2025: 43, 2026: 37.4},
    "shanghai": {2016: 44.1, 2017: 42.9, 2018: 40, 2019: 40.9, 2023: 40.1, 2024: 40.8, 2025: 32.8},
    "paris": {2012: 32.2, 2013: 31.2, 2014: 31.8, 2015: 29.9, 2016: 39.1, 2017: 37.5,
              2018: 34.6, 2019: 40.6, 2021: 37.1, 2022: 37.1, 2023: 40.4, 2024: 45.5, 2025: 35.1},
    "atp finals": {2012: 34.1, 2013: 33.9, 2014: 34, 2015: 34.6, 2016: 42.1, 2017: 42.1,
                    2018: 40.3, 2019: 41.6, 2020: 36.7, 2021: 39.9, 2022: 43.2, 2023: 43.8,
                    2024: 39.9, 2025: 40.1},
    "monte carlo": {2016: 23.7, 2017: 24.9, 2018: 22.1, 2019: 30.3, 2023: 30,
                     2024: 29.1, 2025: 29, 2026: 27.1},
    "madrid": {2016: 22.5, 2017: 20.9, 2018: 21.6, 2019: 27.9, 2023: 26.6,
               2024: 27, 2025: 26.1, 2026: 29.8},
    "rome": {2016: 24, 2017: 22, 2018: 18.9, 2023: 28.6, 2024: 29.3, 2025: 28.9, 2026: 25.4},
    "australian open": {2017: 42, 2020: 43, 2021: 50},
    "roland garros": {2017: 21},
    "wimbledon": {2017: 37},
    "us open": {2017: 35.7, 2020: 43, 2024: 42.8},
}

# Nomes alternativos -> chave canónica em COURT_PACE_INDEX (para bater
# certo com os nomes de torneio como aparecem no NOSSO histórico, que
# podem diferir dos usados no courtspeed.com).
_CPI_NOME_ALIASES = {
    "bnp paribas open": "indian wells", "indian wells masters": "indian wells",
    "miami open": "miami", "sony ericsson open": "miami",
    "national bank open": "canadian open", "rogers cup": "canadian open",
    "montreal": "canadian open", "toronto": "canadian open",
    "cincinnati open": "cincinnati", "western southern open": "cincinnati",
    "shanghai masters": "shanghai", "rolex shanghai masters": "shanghai",
    "shanghai rolex masters": "shanghai",
    "paris masters": "paris", "rolex paris masters": "paris", "bercy": "paris",
    "nitto atp finals": "atp finals", "tour finals": "atp finals",
    "monte carlo masters": "monte carlo", "rolex monte carlo masters": "monte carlo",
    "mutua madrid open": "madrid", "madrid open": "madrid",
    "internazionali bnl d'italia": "rome", "italian open": "rome", "rome masters": "rome",
    "australian open": "australian open", "roland garros": "roland garros",
    "french open": "roland garros", "wimbledon": "wimbledon", "us open": "us open",
}


def _normalize_tournament_name(name) -> Optional[str]:
    if not isinstance(name, str) or not name.strip():
        return None
    n = _normalize_name(name)  # já existe: lowercase, sem acentos
    if n in COURT_PACE_INDEX:
        return n
    if n in _CPI_NOME_ALIASES:
        return _CPI_NOME_ALIASES[n]
    for alias, canon in _CPI_NOME_ALIASES.items():
        if alias in n or n in alias:
            return canon
    return None


def _empirical_tournament_key(name) -> Optional[str]:
    """Stable event key for factual event-level pace observations.

    Provider event labels commonly append the city after ``" - "`` while the
    historical files do not.  Known CPI aliases retain their canonical key;
    unknown events keep a conservative normalized base label so unrelated
    tournaments are never merged merely because they share a city or tier.
    """
    canon = _normalize_tournament_name(name)
    if canon is not None:
        return canon
    if not isinstance(name, str) or not name.strip():
        return None
    base = re.split(r"\s+-\s+", name.strip(), maxsplit=1)[0]
    normalized = _normalize_name(base)
    normalized = re.sub(r"\b(?:19|20)\d{2}\b", " ", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return normalized or None


def _empirical_tournament_candidates(name) -> list[str]:
    if not isinstance(name, str) or not name.strip():
        return []
    candidates = []
    canon = _normalize_tournament_name(name)
    if canon:
        candidates.append(canon)
    parts = re.split(r"\s+-\s+", name.strip(), maxsplit=1)
    for part in parts + [name]:
        normalized = _normalize_name(part)
        normalized = re.sub(r"\b(?:19|20)\d{2}\b", " ", normalized)
        normalized = re.sub(r"\s+", " ", normalized).strip()
        if normalized and normalized not in candidates:
            candidates.append(normalized)
    return candidates


_TOURNAMENT_HISTORY_ALIASES = {
    "u s open": "us open",
    "us open": "us open",
    "tokyo": "tokyo",
    "japan open": "tokyo",
    "kinoshita group japan open tennis championships": "tokyo",
    "beijing": "beijing",
    "china open": "beijing",
    "jinan": "jinan",
    "jinan open": "jinan",
    "jinan challenger": "jinan",
    "olbia": "olbia",
    "olbia challenger": "olbia",
    "wuhan": "wuhan",
    "wuhan open": "wuhan",
    "ningbo": "ningbo",
    "ningbo open": "ningbo",
}
_TOURNAMENT_HISTORY_SPECIAL_MARKERS = (
    "olympic", "road to", "next gen", "davis cup", "laver cup",
    "united cup",
)
_TOURNAMENT_HISTORY_GENERIC_SUFFIXES = {
    "challenger", "championship", "championships", "international",
    "masters", "open", "tennis",
}


def _tournament_history_key(name) -> Optional[str]:
    """Return a conservative cross-provider identity for one event.

    The key removes provider presentation differences, not sporting identity.
    Special competitions and numbered sibling events remain distinct.
    """
    if not isinstance(name, str) or not name.strip():
        return None
    base = re.split(r"\s+-\s+", name.strip(), maxsplit=1)[0]
    normalized = _normalize_name(base)
    normalized = re.sub(r"\b(?:19|20)\d{2}\b", " ", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    if not normalized:
        return None
    if any(marker in normalized for marker in _TOURNAMENT_HISTORY_SPECIAL_MARKERS):
        return normalized

    pace_key = _normalize_tournament_name(base)
    if pace_key is not None:
        return pace_key
    explicit = _TOURNAMENT_HISTORY_ALIASES.get(normalized)
    if explicit is not None:
        return explicit

    tokens = normalized.split()
    while len(tokens) > 1 and tokens[-1] in _TOURNAMENT_HISTORY_GENERIC_SUFFIXES:
        tokens.pop()
    return " ".join(tokens) or None


def _lookup_empirical_court_pace(
    profiles: dict, tournament_name, year: Optional[int], scope: str,
) -> Optional[dict]:
    if not profiles or year is None:
        return None
    candidates = _empirical_tournament_candidates(tournament_name)
    generic = {
        "open", "challenger", "atp", "wta", "masters", "master",
        "championship", "championships", "tennis", "international",
    }
    candidate_sets = [
        {token for token in candidate.split() if token not in generic}
        for candidate in candidates
    ]

    # Current-year evidence wins.  Before enough rounds are complete, the same
    # event from either of the preceding two seasons is an explicitly marked
    # fallback, mirroring the conservative window already used for CPI.
    for candidate_year in (year, year - 1, year - 2):
        for candidate in candidates:
            exact = profiles.get((scope, candidate, candidate_year)) or profiles.get(
                (candidate, candidate_year)
            )
            if exact:
                result = dict(exact)
                result["ano_exato"] = candidate_year == year
                return result

        # Conservative unique token match for sponsor/title variations.
        # Keep only each event's best score so several candidate spellings do
        # not create a false ambiguity against the same profile.
        scored_by_event: dict[str, tuple[float, dict]] = {}
        for key, profile in profiles.items():
            if not isinstance(key, tuple) or len(key) != 3:
                continue
            profile_scope, event_key, event_year = key
            if profile_scope != scope or event_year != candidate_year:
                continue
            event_tokens = {
                token for token in str(event_key).split() if token not in generic
            }
            for tokens in candidate_sets:
                if not tokens or not event_tokens:
                    continue
                score = len(tokens & event_tokens) / max(
                    len(tokens), len(event_tokens)
                )
                if score < 0.75:
                    continue
                previous = scored_by_event.get(str(event_key))
                if previous is None or score > previous[0]:
                    scored_by_event[str(event_key)] = (score, profile)
        scored = sorted(
            (
                (score, event_key, profile)
                for event_key, (score, profile) in scored_by_event.items()
            ),
            key=lambda item: (-item[0], item[1]),
        )
        if not scored:
            continue
        if len(scored) > 1 and scored[0][0] == scored[1][0]:
            continue
        result = dict(scored[0][2])
        result["ano_exato"] = candidate_year == year
        return result
    return None


def _cpi_bucket(cpi: float) -> str:
    if cpi < 30:
        return "slow"
    if cpi < 35:
        return "medium_slow"
    if cpi < 40:
        return "medium"
    if cpi < 45:
        return "medium_fast"
    return "fast"


def _surface_family(surface) -> Optional[str]:
    """Normaliza somente a família de piso necessária para o CPI.

    Não tentamos adivinhar a rapidez de terra batida/relva. Para estes pisos
    o fator de velocidade é deliberadamente não aplicável: a evidência de
    superfície normal continua a ser o contexto apropriado.
    """
    if not isinstance(surface, str) or not surface.strip():
        return None
    normalized = _normalize_name(surface)
    if "hard" in normalized:
        return "hard"
    if "clay" in normalized:
        return "clay"
    if "grass" in normalized:
        return "grass"
    return None


def lookup_court_pace(tournament_name, year: Optional[int]) -> Optional[dict]:
    """Devolve o registo CPI factual para o torneio/ano pedido.

    O retorno preserva ``cpi``, ``bucket`` e ``ano_usado`` por
    compatibilidade, acrescentando proveniência e se o ano é exato. Quando
    o ano exato não existe, usa o mais próximo a até dois anos de distância.
    Devolve ``None`` fora da cobertura do registo factual."""
    canon = _normalize_tournament_name(tournament_name)
    if canon is None:
        return None
    anos = COURT_PACE_INDEX.get(canon) or {}
    if not anos:
        return None
    if year is not None and year in anos:
        cpi = anos[year]
        return {
            "cpi": cpi, "bucket": _cpi_bucket(cpi), "ano_usado": year,
            "ano_exato": True, "source": COURT_PACE_SOURCE,
            "source_url": COURT_PACE_SOURCE_URL, "tournament_key": canon,
        }
    if year is not None:
        proximos = sorted(anos.keys(), key=lambda y: abs(y - year))
        for y in proximos:
            if abs(y - year) <= 2:
                cpi = anos[y]
                return {
                    "cpi": cpi, "bucket": _cpi_bucket(cpi), "ano_usado": y,
                    "ano_exato": False, "source": COURT_PACE_SOURCE,
                    "source_url": COURT_PACE_SOURCE_URL, "tournament_key": canon,
                }
        return None
    # sem ano pedido: usa o mais recente disponível
    y = max(anos.keys())
    cpi = anos[y]
    return {
        "cpi": cpi, "bucket": _cpi_bucket(cpi), "ano_usado": y,
        "ano_exato": False, "source": COURT_PACE_SOURCE,
        "source_url": COURT_PACE_SOURCE_URL, "tournament_key": canon,
    }


def court_pace_context(
    tournament_name, year: Optional[int], surface, *,
    empirical_profiles: Optional[dict] = None,
    empirical_scope: str = "main",
) -> dict:
    """Contexto auditável da velocidade do piso para o jogo atual.

    Em hard, prefere CPI e só depois aceita um perfil empírico ex-ante. Em clay
    e grass declara explicitamente que o fator não é aplicável; isso impede
    que uma classificação de outro tipo de superfície seja usada por engano.
    """
    family = _surface_family(surface)
    if family in {"clay", "grass"}:
        label = "terra batida" if family == "clay" else "relva"
        return {
            "status": "not_applicable", "surface_family": family,
            "motivo_exclusao": f"não aplicável em {label} — usar desempenho na superfície",
        }
    if family != "hard":
        return {
            "status": "unknown_surface", "surface_family": family,
            "motivo_exclusao": "tipo de piso não identificado para classificação de velocidade",
        }
    info = lookup_court_pace(tournament_name, year)
    if info is None and empirical_profiles:
        empirical = _lookup_empirical_court_pace(
            empirical_profiles, tournament_name, year, empirical_scope
        )
        if empirical:
            return {
                "status": "available", "surface_family": "hard",
                **dict(empirical),
            }
    if info is None:
        return {
            "status": "unclassified_hard", "surface_family": "hard",
            "motivo_exclusao": "hard sem classificação factual de velocidade para este torneio",
        }
    return {"status": "available", "surface_family": "hard", **info}


def _history_year_and_date(history: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    raw = history.get("tourney_date")
    if raw is None:
        empty = pd.Series(pd.NaT, index=history.index, dtype="datetime64[ns]")
        return pd.Series(pd.NA, index=history.index, dtype="Int64"), empty
    dates = pd.to_datetime(raw.astype(str), format="%Y%m%d", errors="coerce")
    return dates.dt.year.astype("Int64"), dates


def _court_pace_score_counts(score: object) -> tuple[int, int]:
    """Return completed sets and tie-break sets from a conventional score."""
    if not isinstance(score, str) or not score.strip():
        return 0, 0
    raw = score.upper().strip()
    if any(marker in raw for marker in ("RET", "W/O", " WO", "DEF", "ABD")):
        return 0, 0
    completed = tiebreaks = 0
    for token in raw.split():
        match = re.fullmatch(r"(\d+)-(\d+)(?:\([^)]*\))?", token)
        if not match:
            return 0, 0
        left, right = int(match.group(1)), int(match.group(2))
        if max(left, right) < 6 or left == right:
            return 0, 0
        completed += 1
        if {left, right} == {6, 7}:
            tiebreaks += 1
    return completed, tiebreaks


def _reference_percentile(values: pd.Series, target: float) -> float:
    """Mid-rank percentile; tied event metrics remain neutral, not maximal."""
    numeric = pd.to_numeric(values, errors="coerce").dropna()
    if numeric.empty:
        return 0.5
    lower = float((numeric < target).sum())
    equal = float((numeric == target).sum())
    return (lower + 0.5 * equal) / len(numeric)


def build_empirical_court_speed_profiles(
    history: pd.DataFrame, *, before: Optional[datetime] = None,
) -> dict[tuple[str, str, int], dict]:
    """Build ex-ante hard-court pace buckets from event-wide match dynamics.

    This is deliberately a relative, factual proxy and never labelled CPI.
    The composite combines hold rate, service points won, ace rate and
    tie-break frequency. Each event needs at least 12 completed matches with
    bilateral data. Every component is compared only with hard-court events
    that started earlier in the same circuit, so future tournaments cannot
    classify the past. CourtSpeed CPI remains authoritative whenever it exists.
    """
    cutoff_key = None
    if before is not None:
        parsed_cutoff = pd.Timestamp(before)
        if parsed_cutoff.tzinfo:
            parsed_cutoff = parsed_cutoff.tz_localize(None)
        cutoff_key = parsed_cutoff.date().isoformat()
    history_identity = history.attrs.get("history_cache_key") or id(history)
    cache_key = (str(history_identity), len(history), cutoff_key)
    with _COURT_PACE_PROFILE_CACHE_LOCK:
        cached = _COURT_PACE_PROFILE_CACHE.get(cache_key)
        if cached is not None:
            return cached

    required = {
        "tourney_name", "tourney_date", "surface",
        "w_ace", "l_ace", "w_svpt", "l_svpt", "w_1stWon", "l_1stWon",
        "w_2ndWon", "l_2ndWon", "w_SvGms", "l_SvGms", "w_bpSaved",
        "l_bpSaved", "w_bpFaced", "l_bpFaced", "score",
    }
    if history.empty or not required.issubset(history.columns):
        return {}
    frame = history.copy()
    if "_history_competition_scope" in frame.columns:
        frame["_pace_scope"] = frame["_history_competition_scope"].fillna("main")
    else:
        frame["_pace_scope"] = "main"
    frame["_year"], frame["_event_date"] = _history_year_and_date(frame)
    if before is not None:
        frame = frame[frame["_event_date"] <= parsed_cutoff]
    frame = frame[frame["surface"].map(_surface_family) == "hard"].copy()
    frame["_event_key"] = frame["tourney_name"].map(_empirical_tournament_key)
    numeric = (
        "w_ace", "l_ace", "w_svpt", "l_svpt", "w_1stWon", "l_1stWon",
        "w_2ndWon", "l_2ndWon", "w_SvGms", "l_SvGms", "w_bpSaved",
        "l_bpSaved", "w_bpFaced", "l_bpFaced",
    )
    for column in numeric:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame["_aces"] = frame["w_ace"] + frame["l_ace"]
    frame["_service_points"] = frame["w_svpt"] + frame["l_svpt"]
    frame["_service_points_won"] = (
        frame["w_1stWon"] + frame["w_2ndWon"]
        + frame["l_1stWon"] + frame["l_2ndWon"]
    )
    frame["_service_games"] = frame["w_SvGms"] + frame["l_SvGms"]
    frame["_breaks"] = (
        (frame["w_bpFaced"] - frame["w_bpSaved"])
        + (frame["l_bpFaced"] - frame["l_bpSaved"])
    )
    score_counts = frame["score"].map(_court_pace_score_counts)
    frame["_completed_sets"] = score_counts.map(lambda value: value[0])
    frame["_tiebreak_sets"] = score_counts.map(lambda value: value[1])
    frame = frame[
        frame["_event_key"].notna()
        & frame["_year"].notna()
        & frame["_aces"].notna()
        & (frame["_aces"] >= 0)
        & frame["_service_points"].notna()
        & (frame["_service_points"] > 0)
        & frame["_service_points_won"].notna()
        & (frame["_service_points_won"] >= 0)
        & frame["_service_games"].notna()
        & (frame["_service_games"] > 0)
        & frame["_breaks"].notna()
        & (frame["_breaks"] >= 0)
        & (frame["_breaks"] <= frame["_service_games"])
        & (frame["_completed_sets"] > 0)
    ]
    if frame.empty:
        return {}
    grouped = (
        frame.groupby(["_pace_scope", "_event_key", "_year"], dropna=True)
        .agg(
            event_date=("_event_date", "min"),
            matches=("_service_points", "size"),
            aces=("_aces", "sum"),
            service_points=("_service_points", "sum"),
            service_points_won=("_service_points_won", "sum"),
            service_games=("_service_games", "sum"),
            breaks=("_breaks", "sum"),
            completed_sets=("_completed_sets", "sum"),
            tiebreak_sets=("_tiebreak_sets", "sum"),
        )
        .reset_index()
    )
    grouped = grouped[
        (grouped["matches"] >= COURT_PACE_EMPIRICAL_MIN_MATCHES)
        & (grouped["service_points"] > 0)
    ].copy()
    if grouped.empty:
        return {}
    grouped["ace_rate"] = grouped["aces"] / grouped["service_points"]
    grouped["service_points_won_rate"] = (
        grouped["service_points_won"] / grouped["service_points"]
    )
    grouped["hold_rate"] = (
        grouped["service_games"] - grouped["breaks"]
    ) / grouped["service_games"]
    grouped["break_rate"] = grouped["breaks"] / grouped["service_games"]
    grouped["tiebreak_set_rate"] = (
        grouped["tiebreak_sets"] / grouped["completed_sets"]
    )
    grouped = grouped.sort_values(["event_date", "_event_key"])

    profiles: dict[tuple[str, str, int], dict] = {}
    for row in grouped.to_dict("records"):
        references = grouped[
            (grouped["_pace_scope"] == row["_pace_scope"])
            & (grouped["event_date"] < row["event_date"])
        ]
        if len(references) < COURT_PACE_EMPIRICAL_MIN_REFERENCE_EVENTS:
            continue
        component_percentiles = {
            metric: _reference_percentile(references[metric], float(row[metric]))
            for metric in COURT_PACE_EMPIRICAL_WEIGHTS
        }
        percentile = sum(
            component_percentiles[metric] * weight
            for metric, weight in COURT_PACE_EMPIRICAL_WEIGHTS.items()
        )
        if percentile <= 0.20:
            bucket = "slow"
        elif percentile <= 0.40:
            bucket = "medium_slow"
        elif percentile <= 0.60:
            bucket = "medium"
        elif percentile <= 0.80:
            bucket = "medium_fast"
        else:
            bucket = "fast"
        key = (
            str(row["_pace_scope"]), str(row["_event_key"]), int(row["_year"])
        )
        profiles[key] = {
            "bucket": bucket,
            "source": COURT_PACE_EMPIRICAL_SOURCE,
            "source_url": None,
            "competition_scope": key[0],
            "tournament_key": key[1],
            "ano_usado": key[2],
            "ano_exato": True,
            "proxy_metric": "event_match_dynamics_composite",
            "pace_components": {
                "hold_rate_pct": round(100.0 * float(row["hold_rate"]), 2),
                "break_rate_pct": round(100.0 * float(row["break_rate"]), 2),
                "service_points_won_pct": round(
                    100.0 * float(row["service_points_won_rate"]), 2
                ),
                "ace_rate_pct": round(100.0 * float(row["ace_rate"]), 2),
                "tiebreak_set_rate_pct": round(
                    100.0 * float(row["tiebreak_set_rate"]), 2
                ),
            },
            "component_percentiles": {
                metric: round(100.0 * value, 1)
                for metric, value in component_percentiles.items()
            },
            "event_ace_rate_pct": round(100.0 * float(row["ace_rate"]), 2),
            "event_matches": int(row["matches"]),
            "reference_events": int(len(references)),
            "reference_percentile": round(100.0 * percentile, 1),
        }
    with _COURT_PACE_PROFILE_CACHE_LOCK:
        _COURT_PACE_PROFILE_CACHE[cache_key] = profiles
    return profiles


def _court_speed_player_performance(rows: list[dict], player: str) -> dict:
    """Descriptive player performance inside one pace bucket.

    Win rate remains the decision input. These extra factual splits explain
    *how* the player performs at that pace without silently duplicating the
    separate service, return and recovery factors in the Fenzobot index.
    """
    totals = {
        "service_points": 0.0,
        "service_points_won": 0.0,
        "return_points": 0.0,
        "return_points_won": 0.0,
        "service_games": 0.0,
        "breaks_conceded": 0.0,
        "return_games": 0.0,
        "breaks_made": 0.0,
    }
    service_matches = recovery_attempts = recovery_wins = 0

    def number(value) -> Optional[float]:
        try:
            parsed = float(value)
            return None if pd.isna(parsed) else parsed
        except (TypeError, ValueError):
            return None

    for row in rows:
        is_winner = row.get("winner_name") == player
        own = "w_" if is_winner else "l_"
        opponent = "l_" if is_winner else "w_"
        values = {
            "own_svpt": number(row.get(f"{own}svpt")),
            "own_first_won": number(row.get(f"{own}1stWon")),
            "own_second_won": number(row.get(f"{own}2ndWon")),
            "own_games": number(row.get(f"{own}SvGms")),
            "own_bp_saved": number(row.get(f"{own}bpSaved")),
            "own_bp_faced": number(row.get(f"{own}bpFaced")),
            "opp_svpt": number(row.get(f"{opponent}svpt")),
            "opp_first_won": number(row.get(f"{opponent}1stWon")),
            "opp_second_won": number(row.get(f"{opponent}2ndWon")),
            "opp_games": number(row.get(f"{opponent}SvGms")),
            "opp_bp_saved": number(row.get(f"{opponent}bpSaved")),
            "opp_bp_faced": number(row.get(f"{opponent}bpFaced")),
        }
        if all(value is not None for value in values.values()):
            own_won = values["own_first_won"] + values["own_second_won"]
            opponent_won = values["opp_first_won"] + values["opp_second_won"]
            breaks_conceded = values["own_bp_faced"] - values["own_bp_saved"]
            breaks_made = values["opp_bp_faced"] - values["opp_bp_saved"]
            if (
                values["own_svpt"] > 0
                and values["opp_svpt"] > 0
                and values["own_games"] > 0
                and values["opp_games"] > 0
                and 0 <= breaks_conceded <= values["own_games"]
                and 0 <= breaks_made <= values["opp_games"]
            ):
                service_matches += 1
                totals["service_points"] += values["own_svpt"]
                totals["service_points_won"] += own_won
                totals["return_points"] += values["opp_svpt"]
                totals["return_points_won"] += values["opp_svpt"] - opponent_won
                totals["service_games"] += values["own_games"]
                totals["breaks_conceded"] += breaks_conceded
                totals["return_games"] += values["opp_games"]
                totals["breaks_made"] += breaks_made

        first_set_winner_is_match_winner = _first_set_winner_is_match_winner(
            row.get("score")
        )
        if first_set_winner_is_match_winner is not None:
            player_lost_first = (
                (is_winner and not first_set_winner_is_match_winner)
                or (not is_winner and first_set_winner_is_match_winner)
            )
            if player_lost_first:
                recovery_attempts += 1
                recovery_wins += int(is_winner)

    def percentage(numerator: float, denominator: float) -> Optional[float]:
        return (
            round(100.0 * numerator / denominator, 1)
            if denominator > 0 else None
        )

    return {
        "service_matches": service_matches,
        "hold_rate_pct": percentage(
            totals["service_games"] - totals["breaks_conceded"],
            totals["service_games"],
        ),
        "break_rate_pct": percentage(
            totals["breaks_made"], totals["return_games"]
        ),
        "service_points_won_pct": percentage(
            totals["service_points_won"], totals["service_points"]
        ),
        "return_points_won_pct": percentage(
            totals["return_points_won"], totals["return_points"]
        ),
        "first_set_recovery_pct": percentage(
            recovery_wins, recovery_attempts
        ),
        "first_set_recovery_wins": recovery_wins,
        "first_set_recovery_attempts": recovery_attempts,
    }


def compute_court_speed_form(
    history: pd.DataFrame,
    player: str,
    current_bucket: str,
    *,
    competition_policy: Optional[dict] = None,
    empirical_profiles: Optional[dict] = None,
    before: Optional[datetime] = None,
) -> Optional[dict]:
    """Performance in the same factual hard-court pace bucket."""
    if history.empty or current_bucket is None:
        return None
    name_col = "tourney_name" if "tourney_name" in history.columns else (
        "Tournament" if "Tournament" in history.columns else None
    )
    if name_col is None:
        return None
    resolved = resolve_player_name(history, player)
    if resolved is None:
        return None
    player = resolved
    played = history[
        (history["winner_name"] == player) | (history["loser_name"] == player)
    ].copy()
    if played.empty:
        return None
    played["_year"], played["_event_date"] = _history_year_and_date(played)
    if before is not None:
        cutoff = pd.Timestamp(before).tz_localize(None) if pd.Timestamp(before).tzinfo else pd.Timestamp(before)
        played = played[played["_event_date"] <= cutoff]
    surface_col = "surface" if "surface" in played.columns else (
        "Surface" if "Surface" in played.columns else None
    )
    if surface_col is None:
        return None
    selected = []
    for record in played.to_dict("records"):
        if _surface_family(record.get(surface_col)) != "hard":
            continue
        try:
            event_year = int(record.get("_year"))
        except (TypeError, ValueError):
            event_year = None
        context = lookup_court_pace(record.get(name_col), event_year)
        if context is None and empirical_profiles:
            event_scope = str(
                record.get("_history_competition_scope") or "main"
            )
            context = _lookup_empirical_court_pace(
                empirical_profiles, record.get(name_col), event_year,
                event_scope,
            )
        if context is not None and context["bucket"] == current_bucket:
            selected.append({
                **record,
                "_court_speed_source": context.get("source") or "unknown",
            })
    if not selected:
        return None
    result = competition_evidence.weighted_binary_record(
        selected,
        lambda row: row.get("winner_name") == player,
        active=bool((competition_policy or {}).get("active")),
        policy=competition_policy,
    )
    sample = (
        result.get("weighted_matches")
        if isinstance(result.get("competition_evidence"), dict)
        else result.get("matches")
    )
    return {
        **result,
        "bucket": current_bucket,
        "sample_minimum": COURT_PACE_MIN_MATCHES,
        "eligible_for_index": (
            isinstance(sample, (int, float)) and sample >= COURT_PACE_MIN_MATCHES
        ),
        "classification_sources": sorted({
            str(row.get("_court_speed_source") or "unknown")
            for row in selected
        }),
        "performance_context": _court_speed_player_performance(
            selected, player
        ),
    }

def _round_stage(value: object) -> Optional[str]:
    """Map factual provider round labels to a stable early/late stage.

    Historical ATP files normally use compact codes (``QF``, ``SF``, ``F``),
    while the WTA tennis-data cache uses labels such as ``Quarterfinals`` and
    ``The Final``.  Only explicit, unambiguous labels are mapped; qualifying,
    round-robin and unknown numeric identifiers remain outside this factor.
    """
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        return None
    # Valuebetennis uses stable numeric stages.  Only the unambiguous main
    # draw groups are promoted: 4–7 are early rounds and 9/10/12 are
    # quarter-final/semi-final/final.  Qualifying (1–3), special round-robin
    # stage 8 and unknown stage 11 remain outside this factor.
    raw_text = str(value).strip()
    if re.fullmatch(r"\d+(?:\.0+)?", raw_text):
        numeric = int(float(raw_text))
        if numeric in {4, 5, 6, 7}:
            return "early_rounds"
        if numeric in {9, 10, 12}:
            return "late_rounds"
        return None

    normalized = unicodedata.normalize("NFKD", raw_text)
    normalized = "".join(char for char in normalized if not unicodedata.combining(char))
    normalized = re.sub(r"[^a-z0-9]+", " ", normalized.casefold()).strip()
    compact = normalized.replace(" ", "")
    if compact in {
        "qf", "quarterfinal", "quarterfinals",
        "sf", "semifinal", "semifinals",
        "f", "final", "thefinal",
    }:
        return "late_rounds"
    if compact in {
        "r128", "roundof128", "1stround", "firstround",
        "r64", "roundof64", "2ndround", "secondround",
        "r32", "roundof32", "3rdround", "thirdround",
        "r16", "roundof16", "4thround", "fourthround",
    }:
        return "early_rounds"
    return None


def compute_round_stage_stats(
    history: pd.DataFrame, player: str, *,
    competition_policy: Optional[dict] = None,
) -> Optional[dict]:
    """Early/late-round records reconstructed from match-level history."""
    if history.empty:
        return None
    round_col = next(
        (column for column in ("round", "Round", "round_name", "tourney_round")
         if column in history.columns),
        None,
    )
    if round_col is None:
        return None
    resolved = resolve_player_name(history, player)
    if resolved is None:
        return None
    player = resolved
    played = history[
        (history["winner_name"] == player) | (history["loser_name"] == player)
    ]
    if played.empty:
        return None
    active = bool((competition_policy or {}).get("active"))
    stages = played[round_col].map(_round_stage)
    result: dict = {}
    for label in ("early_rounds", "late_rounds"):
        subset = played[stages == label]
        result[label] = (
            None
            if subset.empty
            else competition_evidence.weighted_binary_record(
                subset.to_dict("records"),
                lambda row: row.get("winner_name") == player,
                active=active,
                policy=competition_policy,
            )
        )
    return result if any(result.values()) else None


def _parse_positive_finite_rank(value: object) -> tuple[Optional[float], str | None]:
    """Validate factual ranking scalars without accepting bools or sentinels."""
    if isinstance(value, bool) or type(value).__name__ in {"bool_", "boolean"}:
        return None, "BOOLEAN_RANK"
    if value is None:
        return None, "MISSING_RANK"
    if isinstance(value, str) and value.strip().casefold() in {
        "", "nan", "none", "null", "n/a", "na", "n/d", "unknown", "<na>",
    }:
        return None, "MISSING_RANK"
    try:
        missing = pd.isna(value)
        if isinstance(missing, bool) and missing:
            return None, "MISSING_RANK"
        if not isinstance(missing, bool) and bool(missing):
            return None, "MISSING_RANK"
    except (TypeError, ValueError):
        return None, "NON_SCALAR_RANK"
    try:
        rank = float(value)
    except (TypeError, ValueError):
        return None, "NON_NUMERIC_RANK"
    if not math.isfinite(rank):
        return None, "NON_FINITE_RANK"
    if rank <= 0:
        return None, "NON_POSITIVE_RANK"
    return rank, None


def compute_opponent_level_stats(
    history: pd.DataFrame, player: str, opponent_rank: object, *,
    competition_policy: Optional[dict] = None,
) -> Optional[dict]:
    """Rebuild performance against today's valid opponent rank band."""
    rank, _target_reason = _parse_positive_finite_rank(opponent_rank)
    if rank is None:
        return None
    if rank <= 10:
        bucket = "top10"
        in_bucket = lambda parsed: parsed <= 10
    elif rank <= 20:
        bucket = "top20"
        in_bucket = lambda parsed: parsed <= 20
    elif rank <= 50:
        bucket = "top50"
        in_bucket = lambda parsed: parsed <= 50
    elif rank <= 100:
        bucket = "top100"
        in_bucket = lambda parsed: parsed <= 100
    else:
        # O endpoint ``perf-breakdown`` do fornecedor termina em ``top100``.
        # Usar top200/top300 aqui criava categorias sem equivalente no
        # fallback agregado e fragmentava desnecessariamente a amostra local,
        # sobretudo nos Challengers. Para qualquer adversário fora do top100,
        # a comparação factual compatível é portanto o universo >100.
        bucket = "outside_top100"
        in_bucket = lambda parsed: parsed > 100
    if history.empty:
        return None
    resolved = resolve_player_name(history, player)
    if resolved is None:
        return None
    played = history[
        (history["winner_name"] == resolved)
        | (history["loser_name"] == resolved)
    ]
    rows = []
    exclusions: dict[str, int] = {}
    for _, row in played.iterrows():
        opponent_value = (
            row.get("loser_rank")
            if row.get("winner_name") == resolved
            else row.get("winner_rank")
        )
        parsed, reason = _parse_positive_finite_rank(opponent_value)
        if parsed is None:
            key = reason or "INVALID_RANK"
            exclusions[key] = exclusions.get(key, 0) + 1
            continue
        if in_bucket(parsed):
            rows.append(row.to_dict())
        else:
            exclusions["OUTSIDE_RANK_BUCKET"] = (
                exclusions.get("OUTSIDE_RANK_BUCKET", 0) + 1
            )
    if not rows:
        return None
    result = competition_evidence.weighted_binary_record(
        rows,
        lambda row: row.get("winner_name") == resolved,
        active=bool((competition_policy or {}).get("active")),
        policy=competition_policy,
    )
    result.update({
        "rank_bucket": bucket,
        "ranking_sample_quality": {
            "target_rank_raw": opponent_rank,
            "target_rank": rank,
            "raw_rows": len(played),
            "eligible_rows": len(rows),
            "excluded_rows": len(played) - len(rows),
            "exclusion_reason_counts": dict(sorted(exclusions.items())),
        },
    })
    return result


def compute_tournament_record_from_history(
    history: pd.DataFrame,
    player: str,
    tournament_id: object,
    tournament_name: str,
    *,
    competition_policy: Optional[dict] = None,
) -> Optional[dict]:
    """Rebuild an exact tournament record without provider aggregates."""
    if history.empty:
        return None
    resolved = resolve_player_name(history, player)
    if resolved is None:
        return None
    played = history[
        (history["winner_name"] == resolved) | (history["loser_name"] == resolved)
    ].copy()
    id_cols = [name for name in ("tourney_id", "tournament_id", "tournamentId") if name in played.columns]
    name_cols = [name for name in ("tourney_name", "tournament_name") if name in played.columns]
    mask = pd.Series(False, index=played.index)
    factual_basis = None
    identity_checked = False
    if tournament_id not in (None, "") and id_cols:
        target = str(tournament_id)
        for column in id_cols:
            mask |= played[column].astype(str) == target
        factual_basis = "TOURNAMENT_ID"
        identity_checked = True
    if not mask.any() and tournament_name and name_cols:
        target_name = _tournament_history_key(tournament_name)
        if target_name is not None:
            for column in name_cols:
                mask |= played[column].map(_tournament_history_key) == target_name
            factual_basis = "CANONICAL_TOURNAMENT_NAME_V1"
            identity_checked = True
    selected = played[mask]
    if selected.empty:
        if not identity_checked:
            return None
        return {
            "wins": 0,
            "losses": 0,
            "matches": 0,
            "observation_status": "NONE_OBSERVED",
            "factual_match_basis": factual_basis,
            "canonical_tournament_key": (
                _tournament_history_key(tournament_name)
                if factual_basis == "CANONICAL_TOURNAMENT_NAME_V1" else None
            ),
            "matched_tournament_names": [],
            "edicoes": 0,
            "win_pct_cru": None,
            "win_pct_ponderado": None,
        }
    record = competition_evidence.weighted_binary_record(
        selected.to_dict("records"),
        lambda row: row.get("winner_name") == resolved,
        active=bool((competition_policy or {}).get("active")),
        policy=competition_policy,
    )
    rate, _sample = competition_evidence.record_rate(record)
    if "tourney_date" in selected.columns:
        years = pd.to_datetime(
            selected["tourney_date"], format="%Y%m%d", errors="coerce"
        ).dt.year.dropna().unique()
        editions = len(years)
    else:
        editions = 0
    record.update({
        "observation_status": "AVAILABLE",
        "factual_match_basis": factual_basis,
        "canonical_tournament_key": (
            _tournament_history_key(tournament_name)
            if factual_basis == "CANONICAL_TOURNAMENT_NAME_V1" else None
        ),
        "matched_tournament_names": sorted({
            str(value) for column in name_cols
            for value in selected[column].dropna().unique()
        }),
        "edicoes": editions,
        "win_pct_cru": round(100 * record["wins"] / record["matches"], 1)
        if record.get("matches") else None,
        "win_pct_ponderado": rate,
    })
    return record


def compute_injury_signal(history: pd.DataFrame, player: str, lookback_matches: int = 5) -> Optional[dict]:
    """
    Sinal aproximado de lesão a partir de desistências/walkovers reais nos
    últimos jogos do histórico (coluna 'score' costuma conter 'RET',
    'W/O' ou 'DEF' quando um jogo termina assim). Não é um relatório
    médico — é um facto verificável extraído dos próprios resultados.
    None se não houver dados suficientes para avaliar.
    """
    if history.empty or "score" not in history.columns or "tourney_date" not in history.columns:
        return None

    resolved = resolve_player_name(history, player)
    if resolved is None:
        return None
    player = resolved

    played = history[(history["winner_name"] == player) | (history["loser_name"] == player)].copy()
    if played.empty:
        return None

    played["tourney_date"] = pd.to_datetime(played["tourney_date"], format="%Y%m%d", errors="coerce")
    played = played.sort_values("tourney_date").tail(lookback_matches)

    markers = ("RET", "W/O", "WO", "DEF")
    retirements = []
    for _, row in played.iterrows():
        score = str(row.get("score", ""))
        if any(marker in score.upper() for marker in markers):
            # só conta como sinal de lesão do próprio jogador se ele foi
            # quem desistiu (perdeu esse jogo) — se ganhou por W/O do
            # adversário, o sinal de lesão é do outro jogador, não deste.
            if row.get("loser_name") == player:
                retirements.append({
                    "date": str(row.get("tourney_date")),
                    "opponent": row.get("winner_name"),
                    "score": score,
                })

    return {
        "matches_checked": len(played),
        "recent_retirements": retirements,  # lista vazia = nenhuma desistência encontrada
    }


# ===== FASE 2: recolha RapidAPI para stats antes só no Sackmann =====
_RECENT_STATS_CACHE: dict = {}
_PROFILE_CACHE: dict = {}
RECENT_STATS_CACHE_MAX_AGE_HOURS = 24 * 3


def fetch_recent_stats(tour: str, player_id: int) -> Optional[dict]:
    """Endpoint h2h/recent-stats/{tour}/{id}: serviço/resposta + sets decisivos."""
    cache_key = f"{tour}:{player_id}"
    cached = _RECENT_STATS_CACHE.get(cache_key)
    if cached is not None:
        age = (datetime.now(timezone.utc) - cached["fetched_at"]).total_seconds() / 3600
        if age < RECENT_STATS_CACHE_MAX_AGE_HOURS:
            return cached["data"]
    persistent = _read_player_cache_entry(tour, player_id, "recent_stats", RECENT_STATS_CACHE_MAX_AGE_HOURS)
    if persistent is not None:
        _RECENT_STATS_CACHE[cache_key] = {"fetched_at": datetime.now(timezone.utc), "data": persistent}
        return persistent
    if not RAPIDAPI_KEY:
        return None
    url = f"{RAPIDAPI_BASE}/h2h/recent-stats/{tour}/{player_id}"
    try:
        resp = _rapidapi_get(url)
        resp.raise_for_status()
        data = resp.json()
        _RECENT_STATS_CACHE[cache_key] = {"fetched_at": datetime.now(timezone.utc), "data": data}
        _write_player_cache_entry(tour, player_id, "recent_stats", data)
        return data
    except requests.RequestException as exc:
        print(f"[aviso] falha a obter recent-stats ({tour}, id {player_id}): {exc}")
        return None


def fetch_player_profile(player_name: str) -> Optional[dict]:
    """Endpoint ms-api/profile/{nome}: perfil do jogador (para a MÃO).
    Usa o NOME (URL-encoded), não o ID."""
    from urllib.parse import quote
    cache_key = player_name.lower().strip()
    cached = _PROFILE_CACHE.get(cache_key)
    if cached is not None:
        age = (datetime.now(timezone.utc) - cached["fetched_at"]).total_seconds() / 3600
        if age < 24 * 30:  # perfil muda raramente -> cache 30 dias
            return cached["data"]
    if not RAPIDAPI_KEY:
        return None
    url = f"{RAPIDAPI_BASE}/ms-api/profile/{quote(player_name)}"
    try:
        resp = _rapidapi_get(url)
        resp.raise_for_status()
        data = resp.json()
        _PROFILE_CACHE[cache_key] = {"fetched_at": datetime.now(timezone.utc), "data": data}
        return data
    except requests.RequestException as exc:
        print(f"[aviso] falha a obter profile ({player_name}): {exc}")
        return None


def compute_serve_return_from_recent_stats(recent_stats: dict) -> Optional[dict]:
    """Serviço/resposta do recent-stats (já em %)."""
    if not isinstance(recent_stats, dict):
        return None
    rs = recent_stats.get("recentStats") or {}
    ps = rs.get("playerStats") or {}
    if not rs:
        return None
    try:
        matches = int(ps.get("statMatchesPlayed"))
    except (TypeError, ValueError):
        return None
    # O endpoint preenche as percentagens com zero quando não tem jogos.
    # Exigir uma amostra positiva impede que esse placeholder seja tratado
    # como uma estatística bilateral comparável.
    if matches <= 0:
        return None
    def _pct(nk, dk):
        num, den = ps.get(nk), ps.get(dk)
        if num is None or not den:
            return None
        return round(100 * num / den, 1)
    fw = rs.get("firstServeWinPer")
    out = {
        "matches_used": matches,
        "avg_first_serve_won_pct": float(fw) if fw is not None else None,
        "avg_second_serve_won_pct": float(rs["secondServeWinPer"]) if rs.get("secondServeWinPer") is not None else None,
        "avg_break_points_saved_pct": float(rs["bpSavedPer"]) if rs.get("bpSavedPer") is not None else None,
        "avg_break_points_converted_pct": float(rs["bpConvertedPer"]) if rs.get("bpConvertedPer") is not None else None,
        "avg_first_serve_in_pct": _pct("firstServe", "firstServeOf"),
    }
    return out if out["avg_first_serve_won_pct"] is not None else None


def compute_serve_return_from_career_stats(career_stats: dict) -> Optional[dict]:
    """Normalise factual career service fields from the vs-all endpoint."""
    if not isinstance(career_stats, dict):
        return None
    ps = (
        career_stats.get("playerStats")
        or career_stats.get("player1Stats")
        or {}
    )
    if not isinstance(ps, dict):
        return None
    try:
        matches = int(ps.get("statMatchesPlayed"))
    except (TypeError, ValueError):
        return None
    if matches <= 0:
        return None

    def _float(key: str) -> Optional[float]:
        value = ps.get(key)
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    def _ratio(numerator: str, denominator: str) -> Optional[float]:
        num = _float(numerator)
        den = _float(denominator)
        if num is None or den is None or den <= 0:
            return None
        return round(100 * num / den, 1)

    first_won = _float("winningOnFirstServePercentage")
    if first_won is None:
        first_won = _ratio("winningOnFirstServe", "winningOnFirstServeOf")
    if first_won is None:
        return None
    second_won = _float("winningOnSecondServePercentage")
    if second_won is None:
        second_won = _ratio("winningOnSecondServe", "winningOnSecondServeOf")
    return {
        "matches_used": matches,
        "avg_first_serve_won_pct": first_won,
        "avg_second_serve_won_pct": second_won,
        "avg_break_points_saved_pct": None,
        "avg_break_points_converted_pct": _float("breakpointsWonPercentage"),
        "avg_first_serve_in_pct": _float("firstServePercentage"),
        "source": "rapidapi_career_stats",
    }


def compute_serve_return_from_rich_stats(rich_stats: dict) -> Optional[dict]:
    """Read career service from current or legacy persisted player sheets."""
    if not isinstance(rich_stats, dict):
        return None
    current = rich_stats.get("career_service")
    if isinstance(current, dict) and current.get("avg_first_serve_won_pct") is not None:
        return dict(current)
    domination = rich_stats.get("domination") or {}
    style = rich_stats.get("style") or {}
    first_won = domination.get("own_first_serve_won_pct")
    matches = style.get("matches_played")
    try:
        first_won = float(first_won)
        matches = int(matches)
    except (TypeError, ValueError):
        return None
    if matches <= 0:
        return None
    return {
        "matches_used": matches,
        "avg_first_serve_won_pct": first_won,
        "avg_second_serve_won_pct": None,
        "avg_break_points_saved_pct": None,
        "avg_break_points_converted_pct": None,
        "avg_first_serve_in_pct": None,
        "source": "rapidapi_career_stats_legacy_sheet",
    }


def compute_deciding_set_from_recent_stats(recent_stats: dict) -> Optional[dict]:
    """Sets decisivos do recent-stats (yearStats)."""
    if not isinstance(recent_stats, dict):
        return None
    ys = recent_stats.get("yearStats") or {}
    pct = ys.get("decidingSetWinPer")
    if pct is None:
        return None
    return {
        "deciding_set_win_pct": float(pct),
        "deciding_set_count": ys.get("decidingSetWinOf"),
        "deciding_set_wins": ys.get("decidingSetWin"),
    }


def compute_deciding_set_from_past_matches(
    matches: list,
    player_id: int,
    *,
    expected_best_of: int,
    competition_policy: Optional[dict] = None,
) -> Optional[dict]:
    """Set decisivo recente com formato comprovado partida a partida.

    O agregado ``recent-stats`` do fornecedor mistura BO3/BO5 no ATP e não
    declara o formato. Esta transformação usa os ``past-matches`` já obtidos
    pelo bot, aceita apenas resultados completos cujo formato coincide com o
    encontro atual e preserva a política de competição aplicada aos restantes
    fatores. Não faz chamadas adicionais.
    """
    if expected_best_of not in (3, 5) or not matches:
        return None
    rows = []
    for match in matches:
        parsed = _game_differential_from_recent_match(match, player_id)
        if parsed is None:
            continue
        best_of, _won, _margin = parsed
        if best_of != expected_best_of:
            continue
        if _count_completed_sets(match.get("result")) != expected_best_of:
            continue
        rows.append(match)
    if not rows:
        return None
    record = competition_evidence.weighted_binary_record(
        rows,
        lambda row: row.get("match_winner") == player_id,
        active=bool((competition_policy or {}).get("active")),
        policy=competition_policy,
    )
    rate, sample = competition_evidence.record_rate(record)
    if rate is None or not sample:
        return None
    return {
        **record,
        "matches_went_the_distance": record.get("matches"),
        "win_rate_pct": rate,
        "decision_sample": sample,
        "source": "rapidapi_past_matches_format_verified",
    }


def _extract_hand(plays_str) -> Optional[str]:
    if not plays_str or not isinstance(plays_str, str):
        return None
    s = plays_str.lower()
    if "left" in s:
        return "L"
    if "right" in s:
        return "R"
    return None


def compute_hand_from_profile(profile: dict) -> Optional[str]:
    """Mão do jogador do perfil ms-api."""
    if not isinstance(profile, dict):
        return None
    d = profile.get("data", profile)
    info = d.get("information") or {}
    return _extract_hand(info.get("plays") or d.get("plays"))


def resolve_handedness_matchup(
    handedness_stats: Optional[dict], opponent_hand: Optional[str]
) -> Optional[dict]:
    """Resolve the selected opponent hand using the policy-aware record."""
    if not isinstance(handedness_stats, dict) or opponent_hand not in ("L", "R"):
        return None
    key = "vs_left_handed" if opponent_hand == "L" else "vs_right_handed"
    sub = handedness_stats.get(key)
    rate, sample = competition_evidence.record_rate(sub)
    if rate is None or not sample:
        return None
    result = {
        "win_pct": round(rate, 1),
        "matches": sample,
        "opponent_hand": opponent_hand,
    }
    if isinstance(sub, dict) and isinstance(sub.get("competition_evidence"), dict):
        result["competition_evidence"] = sub["competition_evidence"]
    return result


def compute_scenarios_from_past_matches(
    past_matches: list, player_id: int, expected_best_of: Optional[int] = None, *,
    competition_policy: Optional[dict] = None,
) -> Optional[dict]:
    """First-set scenarios reconstructed from match rows with source provenance."""
    if not past_matches:
        return None
    lost_rows = []
    won_rows = []
    for match in past_matches:
        if not isinstance(match, dict):
            continue
        if expected_best_of is not None:
            raw_best_of = match.get("bestOf") or match.get("best_of") or match.get("bestOfSets")
            try:
                if int(float(raw_best_of)) != expected_best_of:
                    continue
            except (TypeError, ValueError):
                continue
        result = match.get("result")
        winner = match.get("match_winner")
        p1, p2 = match.get("player1Id"), match.get("player2Id")
        if not result or winner is None or player_id not in (p1, p2):
            continue
        sets = []
        for token in str(result).split():
            try:
                left, right = token.split("(")[0].split("-")
                sets.append((int(left), int(right)))
            except (ValueError, TypeError):
                continue
        if not sets:
            continue
        player_is_p1 = player_id == p1
        first = sets[0]
        won_first = (first[0] > first[1]) if player_is_p1 else (first[1] > first[0])
        row = {**match, "_player_won": winner == player_id}
        (won_rows if won_first else lost_rows).append(row)
    out = {}
    active = bool((competition_policy or {}).get("active"))
    for rows, prefix in ((lost_rows, "first_set_lose"), (won_rows, "first_set_win")):
        if not rows:
            continue
        record = competition_evidence.weighted_binary_record(
            rows,
            lambda row: bool(row.get("_player_won")),
            active=active,
            policy=competition_policy,
        )
        rate, sample = competition_evidence.record_rate(record)
        out[f"{prefix}_then_win_pct"] = round(rate) if rate is not None else None
        out[f"{prefix}_count"] = sample
        out[f"{prefix}_record"] = record
    if expected_best_of in (3, 5) and "first_set_lose_record" in out:
        lost_record = out["first_set_lose_record"]
        out[f"bo{expected_best_of}"] = {
            "matches_lost_set1": len(lost_rows),
            "weighted_matches_lost_set1": out.get("first_set_lose_count"),
            "comeback_rate_pct": out.get("first_set_lose_then_win_pct"),
            "competition_evidence": lost_record.get("competition_evidence"),
        }
    return out or None


def compute_layoff_from_past_matches(past_matches: list, player_id: int, match_date) -> Optional[dict]:
    """Regresso de lesão: maior gap entre jogos + dias desde o último."""
    if not past_matches:
        return None
    datas = []
    for m in past_matches:
        if not isinstance(m, dict):
            continue
        if player_id not in (m.get("player1Id"), m.get("player2Id")):
            continue
        raw = m.get("date")
        if not raw:
            continue
        try:
            datas.append(datetime.fromisoformat(raw.replace("Z", "+00:00")))
        except (ValueError, AttributeError):
            continue
    if len(datas) < 2:
        return None
    datas.sort(reverse=True)
    dias_ultimo = (match_date - datas[0]).days if match_date else None
    maior_gap = max((datas[i] - datas[i + 1]).days for i in range(len(datas) - 1))
    return {"days_since_last_match": dias_ultimo, "days_out": maior_gap}


def compute_serve_return_stats(
    history: pd.DataFrame,
    player: str,
    n_matches: int,
    *,
    competition_policy: Optional[dict] = None,
) -> Optional[dict]:
    """Recent serve metrics, preserving raw values and weighted counterparts."""
    required = {
        "w_ace", "w_df", "w_svpt", "w_1stIn", "w_1stWon",
        "w_2ndWon", "w_bpSaved", "w_bpFaced",
    }
    if history.empty or not required.issubset(history.columns):
        return None
    resolved = resolve_player_name(history, player)
    if resolved is None:
        return None
    player = resolved
    played = history[
        (history["winner_name"] == player) | (history["loser_name"] == player)
    ].copy()
    if played.empty:
        return None
    if "tourney_date" in played.columns:
        played["tourney_date"] = pd.to_datetime(
            played["tourney_date"], format="%Y%m%d", errors="coerce"
        )
        played = played.sort_values("tourney_date")
    played = played.tail(n_matches)

    def _float(value):
        try:
            parsed = float(value)
            return None if pd.isna(parsed) else parsed
        except (ValueError, TypeError):
            return None

    def _ratio(num_key, den_key, row):
        numerator, denominator = _float(row.get(num_key)), _float(row.get(den_key))
        if numerator is None or denominator is None or denominator <= 0:
            return None
        return numerator / denominator

    observations = []
    for record in played.to_dict("records"):
        prefix = "w_" if record.get("winner_name") == player else "l_"
        if (_float(record.get(f"{prefix}svpt")) or 0) <= 0:
            continue
        observations.append({
            "record": record,
            "values": {
                "ace_pct": _ratio(f"{prefix}ace", f"{prefix}svpt", record),
                "df_pct": _ratio(f"{prefix}df", f"{prefix}svpt", record),
                "first_in_pct": _ratio(f"{prefix}1stIn", f"{prefix}svpt", record),
                "first_won_pct": _ratio(f"{prefix}1stWon", f"{prefix}1stIn", record),
                "bp_saved_pct": _ratio(f"{prefix}bpSaved", f"{prefix}bpFaced", record),
            },
        })
    if not observations:
        return None

    def _average(items, key):
        values = [
            (item["values"].get(key), item.get("weight", 1.0))
            for item in items if item["values"].get(key) is not None
        ]
        denominator = sum(weight for _value, weight in values)
        return (
            round(sum(value * weight for value, weight in values) / denominator, 3)
            if denominator > 0 else None
        )

    result = {
        "matches_used": len(observations),
        "avg_ace_pct": _average(observations, "ace_pct"),
        "avg_double_fault_pct": _average(observations, "df_pct"),
        "avg_first_serve_in_pct": _average(observations, "first_in_pct"),
        "avg_first_serve_won_pct": _average(observations, "first_won_pct"),
        "avg_break_points_saved_pct": _average(observations, "bp_saved_pct"),
    }
    policy_active = bool((competition_policy or {}).get("active"))
    weighted_observations = observations
    selection_counts = {
        "selection_unresolved_excluded": 0,
        "selection_zero_weight_included": 0,
        "selection_partial_weight_included": 0,
    }
    if policy_active:
        # Mantém exatamente a mesma janela dos últimos N jogos. Uma linha sem
        # competição classificável continua fail-closed, mas é excluída
        # individualmente em vez de apagar os restantes jogos ATP factuais.
        # Não procuramos um jogo N+1, preservando a comparabilidade da amostra.
        selected = []
        for item in observations:
            classification = competition_evidence.classify_selected_match(
                item["record"], competition_policy
            )
            weight = classification.get("weight")
            if weight is None:
                selection_counts["selection_unresolved_excluded"] += 1
                continue
            if float(weight) <= 0:
                selection_counts["selection_zero_weight_included"] += 1
            elif float(weight) < 1:
                selection_counts["selection_partial_weight_included"] += 1
            selected.append(item)
        weighted_observations = selected

    weighted = competition_evidence.weighted_observations(
        [item["record"] for item in weighted_observations],
        active=policy_active,
        policy=competition_policy,
    )
    evidence = weighted.get("competition_evidence")
    if evidence is not None:
        evidence.update(selection_counts)
        result["competition_evidence"] = evidence
        if evidence.get("eligible_for_performance") is True:
            weighted_items = [
                {**item, "weight": weight}
                for item, (_record, weight) in zip(
                    weighted_observations, weighted["records"], strict=True
                )
            ]
            result["weighted_matches_used"] = evidence.get("weighted_matches")
            for output, metric in (
                ("weighted_avg_ace_pct", "ace_pct"),
                ("weighted_avg_double_fault_pct", "df_pct"),
                ("weighted_avg_first_serve_in_pct", "first_in_pct"),
                ("weighted_avg_first_serve_won_pct", "first_won_pct"),
                ("weighted_avg_break_points_saved_pct", "bp_saved_pct"),
            ):
                result[output] = _average(weighted_items, metric)
        else:
            result["weighted_matches_used"] = None
    return result

# H2H rico via RapidAPI/matchstat (cache de 24h).
_H2H_CACHE: dict = {}
H2H_CACHE_MAX_AGE_HOURS = 24


def _h2h_cache_key(tour: str, player1_id: int, player2_id: int) -> str:
    # ordem consistente independentemente de quem é "player1"/"player2"
    ids = sorted([int(player1_id), int(player2_id)])
    return f"{tour}:{ids[0]}:{ids[1]}"


def fetch_h2h_matches(tour: str, player1_id: int, player2_id: int) -> Optional[list]:
    """Compatibility wrapper returning only the provider's H2H match list."""
    data, _coverage = fetch_h2h_matches_with_coverage(tour, player1_id, player2_id)
    return data


def fetch_h2h_matches_with_coverage(
    tour: str, player1_id: int, player2_id: int,
) -> tuple[Optional[list], dict]:
    """Fetch H2H rows while preserving verified zeroes and provider failures."""
    endpoint_family = f"{tour}/h2h/matches"
    source = f"rapidapi_{tour}_h2h_matches"

    def _coverage(
        status: str, *, reason: Optional[str] = None,
        http_status: Optional[int] = None, cache_status: str = "MISS",
        observed_matches: Optional[int] = None,
    ) -> dict:
        result = {
            "status": status,
            "source": source,
            "endpoint_family": endpoint_family,
            "reason": reason,
            "cache_status": cache_status,
        }
        if http_status is not None:
            result["http_status"] = int(http_status)
        if observed_matches is not None:
            result["observed_matches"] = int(observed_matches)
        return result

    cache_key = f"matches:{_h2h_cache_key(tour, player1_id, player2_id)}"
    cached = _H2H_CACHE.get(cache_key)
    if cached is not None:
        age_hours = (datetime.now(timezone.utc) - cached["fetched_at"]).total_seconds() / 3600
        if age_hours < H2H_CACHE_MAX_AGE_HOURS:
            data = cached["data"]
            return data, _coverage(
                "AVAILABLE" if data else "NONE_OBSERVED",
                reason=None if data else "no_prior_head_to_head_observed",
                cache_status="HIT", observed_matches=len(data),
            )

    if not RAPIDAPI_KEY:
        return None, _coverage("UNAVAILABLE", reason="rapidapi_key_unavailable")

    url = f"{RAPIDAPI_BASE}/{tour}/h2h/matches/{player1_id}/{player2_id}/"
    resp = None
    try:
        resp = _rapidapi_get(url)
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            return None, _coverage("UNAVAILABLE", reason="invalid_provider_payload")
        data = payload["data"]
        _H2H_CACHE[cache_key] = {"fetched_at": datetime.now(timezone.utc), "data": data}
        return data, _coverage(
            "AVAILABLE" if data else "NONE_OBSERVED",
            reason=None if data else "no_prior_head_to_head_observed",
            observed_matches=len(data),
        )
    except (requests.RequestException, ValueError, TypeError) as exc:
        print(f"[aviso] falha a obter h2h/matches ({tour}, {player1_id} vs {player2_id}): {exc}")
        status_code = getattr(getattr(exc, "response", None), "status_code", None)
        reason = f"http_{status_code}" if status_code else "provider_request_failed"
        return None, _coverage("UNAVAILABLE", reason=reason, http_status=status_code)


def fetch_h2h_stats(tour: str, player1_id: int, player2_id: int) -> Optional[dict]:
    data, _coverage = fetch_h2h_stats_with_coverage(tour, player1_id, player2_id)
    return data


def fetch_h2h_stats_with_coverage(
    tour: str, player1_id: int, player2_id: int,
) -> tuple[Optional[dict], dict]:
    """
    Stats agregadas do confronto direto (serviço, resposta, break points,
    sets decisivos, tiebreaks, por piso/tier) — específicas a este par de
    jogadores, via matchstat. Devolve também proveniência explícita para que
    uma falha desta família não seja confundida com perda do H2H factual.
    """
    endpoint_family = f"{tour}/h2h/stats"
    source = f"rapidapi_{tour}_h2h_stats"

    def _coverage(
        status: str,
        *,
        reason: Optional[str] = None,
        http_status: Optional[int] = None,
        cache_status: str = "MISS",
    ) -> dict:
        result = {
            "status": status,
            "source": source,
            "endpoint_family": endpoint_family,
            "reason": reason,
            "cache_status": cache_status,
        }
        if http_status is not None:
            result["http_status"] = int(http_status)
        return result

    cache_key = f"stats:{_h2h_cache_key(tour, player1_id, player2_id)}"
    cached = _H2H_CACHE.get(cache_key)
    if cached is not None:
        age_hours = (datetime.now(timezone.utc) - cached["fetched_at"]).total_seconds() / 3600
        if age_hours < H2H_CACHE_MAX_AGE_HOURS:
            data = cached["data"]
            return data, _coverage(
                "AVAILABLE" if data else "UNAVAILABLE",
                reason=None if data else "provider_data_unavailable",
                cache_status="HIT",
            )

    if not RAPIDAPI_KEY:
        return None, _coverage("UNAVAILABLE", reason="rapidapi_key_unavailable")

    url = f"{RAPIDAPI_BASE}/{tour}/h2h/stats/{player1_id}/{player2_id}/"
    resp = None
    try:
        resp = _rapidapi_get(url)
        resp.raise_for_status()
        data = resp.json().get("data")
        _H2H_CACHE[cache_key] = {"fetched_at": datetime.now(timezone.utc), "data": data}
        return data, _coverage(
            "AVAILABLE" if data else "UNAVAILABLE",
            reason=None if data else "provider_data_unavailable",
        )
    except requests.RequestException as exc:
        print(f"[aviso] falha a obter h2h/stats ({tour}, {player1_id} vs {player2_id}): {exc}")
        response = getattr(exc, "response", None) or resp
        http_status = getattr(response, "status_code", None)
        reason = f"http_{http_status}" if http_status is not None else "request_error"
        return None, _coverage(
            "UNAVAILABLE", reason=reason, http_status=http_status,
        )


# --------------------------------------------------------------------- #
# 7. Ranking oficial ao vivo via matchstat (cache semanal — os rankings
#    ATP/WTA só mudam à segunda-feira, não vale buscar mais vezes).
# --------------------------------------------------------------------- #
_OFFICIAL_RANKING_CACHE: dict = {}
OFFICIAL_RANKING_CACHE_MAX_AGE_HOURS = 24 * 7  # 7 dias


def fetch_official_ranking(tour: str) -> Optional[dict]:
    """
    Devolve um dict {nome_normalizado: {'rank', 'points', 'player_id'}}
    com o ranking oficial atual do tour, ou None se falhar. Um só pedido
    traz a lista inteira. Cacheado 7 dias (rankings mudam à segunda).

    O nome é normalizado (minúsculas, sem acentos) para poder cruzar com
    os nomes que vêm das fixtures/histórico.
    """
    cached = _OFFICIAL_RANKING_CACHE.get(tour)
    if cached is not None:
        age_hours = (datetime.now(timezone.utc) - cached["fetched_at"]).total_seconds() / 3600
        if age_hours < OFFICIAL_RANKING_CACHE_MAX_AGE_HOURS:
            return cached["data"]

    if not RAPIDAPI_KEY:
        return None

    url = f"{RAPIDAPI_BASE}/{tour}/ranking/singles/"
    try:
        resp = _rapidapi_get(url)
        resp.raise_for_status()
        rows = resp.json().get("data", [])
        ranking_map: dict = {}
        for row in rows:
            player = row.get("player") or {}
            name = player.get("name")
            if not name:
                continue
            key = _normalize_name(name)
            ranking_map[key] = {
                "name": name,
                "rank": row.get("position"),
                "points": row.get("point") or row.get("rankingPoints"),
                "player_id": player.get("id"),
            }
        _OFFICIAL_RANKING_CACHE[tour] = {"fetched_at": datetime.now(timezone.utc), "data": ranking_map}
        print(f"[info] ranking oficial {tour}: {len(ranking_map)} jogadores carregados.")
        return ranking_map
    except requests.RequestException as exc:
        print(f"[aviso] falha a obter ranking oficial {tour}: {exc}")
        return None


def resolve_official_ranking(
    ranking: Optional[dict], player_name: str, player_id: object = None,
) -> tuple[Optional[dict], Optional[str]]:
    """Resolve ranking por ID antes de aceitar um cruzamento de nomes.

    As fixtures e a lista oficial nem sempre usam exactamente a mesma grafia.
    Um ID coincidente é prova canónica; só sem ID disponível/na lista usamos o
    nome normalizado (ou a ponte de abreviação já auditada). Ausência nunca é
    transformada numa classificação baixa inventada.
    """
    if not ranking:
        return None, None
    if player_id is not None:
        wanted = str(player_id)
        for entry in ranking.values():
            if str((entry or {}).get("player_id")) == wanted:
                return entry, "rapidapi_official_ranking_id"
    normalized = _normalize_name(player_name)
    if normalized in ranking:
        return ranking[normalized], "rapidapi_official_ranking_name"
    matched = _match_abbreviated_name_to_ranking(player_name, ranking)
    if matched is not None:
        return matched, "rapidapi_official_ranking_name"
    return None, None


_CAREER_STATS_CACHE: dict = {}
CAREER_STATS_CACHE_MAX_AGE_HOURS = 24 * 7  # 7 dias — stats de carreira mudam devagar


def fetch_player_career_stats(tour: str, player_id: int) -> Optional[dict]:
    """
    Stats de carreira do jogador contra TODOS os adversários (endpoint
    getH2HVsAllOppStats), por ID matchstat. Rico: serviço, resposta,
    break points, 1º set (ganho/perdido → resultado), set decisivo,
    tiebreaks, duração média, por piso e por nível de torneio. Cobre ATP
    e WTA por igual. Cache 7 dias. None se falhar.
    """
    cache_key = f"{tour}:{player_id}"
    cached = _CAREER_STATS_CACHE.get(cache_key)
    if cached is not None:
        age_hours = (datetime.now(timezone.utc) - cached["fetched_at"]).total_seconds() / 3600
        if age_hours < CAREER_STATS_CACHE_MAX_AGE_HOURS:
            return cached["data"]

    persistent = _read_player_cache_entry(
        tour,
        player_id,
        "career_stats",
        CAREER_STATS_CACHE_MAX_AGE_HOURS,
    )
    if persistent is not None:
        _CAREER_STATS_CACHE[cache_key] = {
            "fetched_at": datetime.now(timezone.utc),
            "data": persistent,
        }
        return persistent

    if not RAPIDAPI_KEY:
        return None

    url = f"{RAPIDAPI_BASE}/{tour}/h2h/vs-all-stats/{player_id}/"
    try:
        resp = _rapidapi_get(url)
        resp.raise_for_status()
        data = resp.json().get("data")
        _CAREER_STATS_CACHE[cache_key] = {"fetched_at": datetime.now(timezone.utc), "data": data}
        _write_player_cache_entry(tour, player_id, "career_stats", data)
        return data
    except requests.RequestException as exc:
        print(f"[aviso] falha a obter career stats ({tour}, id {player_id}): {exc}")
        return None


_PERF_BREAKDOWN_CACHE: dict = {}
PERF_BREAKDOWN_CACHE_MAX_AGE_HOURS = 24 * 7  # 7 dias


_RECENT_MATCHES_CACHE: dict = {}
# Um jogador pode voltar a jogar no dia seguinte. Com 24h, uma execução
# matinal reutilizava a fotografia anterior ao encontro da véspera (caso
# Ignacio Buse, 26/08/2026). Quatro horas mantém a poupança dentro da mesma
# execução e garante uma atualização diária suficientemente recente.
RECENT_MATCHES_CACHE_MAX_AGE_HOURS = 4


def fetch_player_recent_matches(
    tour: str,
    player_id: int,
    *,
    force_refresh: bool = False,
) -> Optional[list]:
    """
    Jogos recentes do jogador (endpoint past-matches), por ID matchstat.
    Devolve uma lista de jogos (mais recente primeiro), cada um com date
    (ISO), tournamentId, match_winner, result, player1Id, player2Id.
    É a fonte FIÁVEL para a fadiga real: inclui os jogos do torneio em
    curso (que o histórico Sackmann/tennis-data só regista com atraso).

    Por defeito usa cache de 4 horas. ``force_refresh=True`` é reservado à
    análise pré-jogo em torneios em curso: consulta de novo a API antes de
    calcular forma/fadiga para que uma vitória ou derrota da ronda anterior
    não fique escondida por uma fotografia antiga. Se a chamada fresca
    falhar, preserva o comportamento resiliente e usa a cache ainda válida.
    """
    cache_key = f"{tour}:{player_id}"
    cached = _RECENT_MATCHES_CACHE.get(cache_key)
    if cached is not None and not force_refresh:
        age_hours = (datetime.now(timezone.utc) - cached["fetched_at"]).total_seconds() / 3600
        if age_hours < RECENT_MATCHES_CACHE_MAX_AGE_HOURS:
            return cached["data"]

    persistent = _read_player_cache_entry(
        tour,
        player_id,
        "recent_matches",
        RECENT_MATCHES_CACHE_MAX_AGE_HOURS,
    )
    if persistent is not None and not force_refresh:
        _RECENT_MATCHES_CACHE[cache_key] = {
            "fetched_at": datetime.now(timezone.utc),
            "data": persistent,
        }
        return persistent

    if not RAPIDAPI_KEY:
        # Sem credencial não há como refrescar; a cache continua a ser melhor
        # do que descartar toda a evidência recente.
        if cached is not None:
            return cached["data"]
        return persistent

    url = f"{RAPIDAPI_BASE}/{tour}/player/past-matches/{player_id}"
    try:
        resp = _rapidapi_get(url)
        resp.raise_for_status()
        data = resp.json().get("data")
        if not isinstance(data, list):
            data = None
        _RECENT_MATCHES_CACHE[cache_key] = {"fetched_at": datetime.now(timezone.utc), "data": data}
        _write_player_cache_entry(tour, player_id, "recent_matches", data)
        return data
    except requests.RequestException as exc:
        print(f"[aviso] falha a obter jogos recentes ({tour}, id {player_id}): {exc}")
        # Uma indisponibilidade temporária da fonte não deve anular a análise
        # factual que já tínhamos. O relatório mantém a proveniência/cobertura
        # normal; esta é apenas uma degradação de frescura.
        if cached is not None:
            return cached["data"]
        return persistent


def compute_fatigue_from_recent(recent_matches: list, player_id: int,
                                 match_date: datetime, current_tournament_id=None) -> Optional[dict]:
    """
    Fadiga REAL a partir dos jogos recentes da API (past-matches). Corrige
    o bug de o histórico ignorar os jogos do torneio em curso (dava "25
    dias" a quem está nas meias-finais). Calcula:
      - days_since_last_match (real)
      - matches_last_3d / _7d / _14d
      - matches_this_tournament (carga acumulada esta semana — o sinal que
        importa nas fases finais)
      - sets_last_7d (contados do campo result)
    """
    if not recent_matches:
        return None

    played = []  # (data, é_do_torneio_atual, n_sets)
    for m in recent_matches:
        if not isinstance(m, dict):
            continue
        # confirmar que o jogo envolve este jogador
        if player_id not in (m.get("player1Id"), m.get("player2Id")):
            continue
        raw_date = m.get("date")
        if not raw_date:
            continue
        try:
            d = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            continue
        # só jogos ANTES do jogo que estamos a analisar (não jogos futuros)
        if d >= match_date:
            continue
        # contar sets a partir do result ("6-4 3-6 6-3" = 3 sets)
        result = m.get("result") or ""
        n_sets = len([s for s in result.split() if "-" in s]) if result else 0
        is_current = (current_tournament_id is not None
                      and m.get("tournamentId") == current_tournament_id)
        played.append((d, is_current, n_sets))

    if not played:
        return None

    played.sort(key=lambda x: x[0], reverse=True)
    last_date = played[0][0]
    days_since = (match_date - last_date).days

    def _count_within(days):
        cutoff = match_date - timedelta(days=days)
        return sum(1 for d, _, _ in played if d >= cutoff)

    sets_7d = sum(n for d, _, n in played if d >= match_date - timedelta(days=7))
    matches_tourn = sum(1 for _, is_cur, _ in played if is_cur)

    return {
        "days_since_last_match": days_since,
        "matches_last_3d": _count_within(3),
        "matches_last_7d": _count_within(7),
        "matches_last_14d": _count_within(14),
        "matches_this_tournament": matches_tourn,
        "sets_last_7d": sets_7d,
        # CORREÇÃO (11/08/2026): o motor lia este campo para detetar "último
        # jogo foi longo" (escala o peso da fadiga), mas nunca existia —
        # sempre None, essa escalada nunca disparava. Já temos o nº de sets
        # de cada jogo em `played` (index 2); o mais recente é played[0].
        "last_match_sets": played[0][2] if played else None,
        "fatigue_source": "api_recent",  # marca que veio da fonte fiável
    }


def compute_h2h_from_api(h2h_matches: list, player_a_id: int, player_b_id: int,
                          current_surface: Optional[str] = None,
                          tour: Optional[str] = None, *,
                          competition_policy: Optional[dict] = None) -> Optional[dict]:
    """
    H2H calculado a partir da lista de confrontos da RapidAPI (fetch_h2h_matches),
    para não depender do histórico Sackmann (partido para WTA). Mesmo formato
    que compute_h2h: {overall:{a_wins,b_wins,total_matches}, on_surface, surface}.

    CORREÇÃO (22/08/2026): a resposta do h2h/matches NÃO traz o piso de cada
    confronto (confirmado em log real: só vem tournamentId, sem court/surface).
    Por isso o "confronto direto por piso" saía sempre a zeros. Agora, quando o
    piso não vem no confronto, resolve-se via tournamentId com get_tournament_info
    (quase sempre em cache — não gasta chamadas novas na prática). Requer 'tour'.
    """
    if not h2h_matches:
        return None

    policy_active = bool((competition_policy or {}).get("active"))
    tournament_info_cache: dict[str, Optional[dict]] = {}

    def _tournament_info_for_match(m):
        tid = m.get("tournamentId")
        if tid is None or not tour:
            return None
        key = str(tid)
        if key not in tournament_info_cache:
            try:
                tournament_info_cache[key] = get_tournament_info(tid, tour)
            except Exception:
                tournament_info_cache[key] = None
        return tournament_info_cache[key]

    def _enrich_competition_identity(m):
        """Attach exact tournament metadata needed by the ATP policy.

        The H2H endpoint commonly returns only ``tournamentId``.  Surface
        resolution already looked that id up, but the resulting name/tier was
        not carried into the competition-evidence classifier.  Consequently a
        real ATP or Challenger H2H could be displayed factually and still be
        discarded by the scoring engine as unresolved.
        """
        enriched = dict(m)
        if not policy_active:
            return enriched
        info = _tournament_info_for_match(m)
        if isinstance(info, dict):
            if info.get("name") and not any(
                enriched.get(key)
                for key in ("tourney_name", "tournament_name", "tournamentName")
            ):
                enriched["tournament_name"] = info["name"]
            if info.get("tier") and not enriched.get("tier"):
                enriched["tier"] = info["tier"]
            if info.get("surface") and not any(
                enriched.get(key) for key in ("surface", "court", "courtName")
            ):
                enriched["surface"] = info["surface"]
        return enriched

    def _piso_do_confronto(m):
        # 1) campos diretos, torneio aninhado e courtId conhecidos.
        family = _recent_match_surface_family(m)
        if family:
            return family
        # 2) resolver via tournamentId (fallback) — usa cache
        tid = m.get("tournamentId")
        if tid is not None and tour:
            info = _tournament_info_for_match(m)
            if info and info.get("surface"):
                return _normalize_surface_family(info["surface"])
        return None

    a_wins = b_wins = 0
    a_surf = b_surf = 0
    valid_matches = []
    surface_matches = []
    _cur = _normalize_surface_family(current_surface) if current_surface else None
    for m in h2h_matches:
        if not isinstance(m, dict):
            continue
        winner = m.get("match_winner") or m.get("winnerId") or m.get("winner")
        if winner is None:
            continue
        # piso do confronto (direto ou resolvido via torneio), comparado por
        # FAMÍLIA de piso (hard/clay/grass), não por igualdade de texto.
        fam_confronto = _piso_do_confronto(m)
        same_surface = bool(_cur and fam_confronto and fam_confronto == _cur)
        enriched_match = _enrich_competition_identity(m)
        if str(winner) == str(player_a_id):
            a_wins += 1
            valid_matches.append(enriched_match)
            if same_surface:
                a_surf += 1
                surface_matches.append(enriched_match)
        elif str(winner) == str(player_b_id):
            b_wins += 1
            valid_matches.append(enriched_match)
            if same_surface:
                b_surf += 1
                surface_matches.append(enriched_match)
    total = a_wins + b_wins
    if total == 0:
        return None
    def _weighted(rows):
        record = competition_evidence.weighted_binary_record(
            rows,
            lambda row: (
                row.get("match_winner") or row.get("winnerId") or row.get("winner")
            ) is not None and str(
                row.get("match_winner") or row.get("winnerId") or row.get("winner")
            ) == str(player_a_id),
            active=policy_active,
                policy=competition_policy,
        )
        if not policy_active:
            return {}
        return {
            "weighted_a_wins": record.get("weighted_wins"),
            "weighted_b_wins": record.get("weighted_losses"),
            "weighted_total_matches": record.get("weighted_matches"),
            "competition_evidence": record.get("competition_evidence"),
        }

    overall = {"a_wins": a_wins, "b_wins": b_wins, "total_matches": total}
    overall.update(_weighted(valid_matches))
    on_surface = None
    if current_surface and (a_surf + b_surf) > 0:
        on_surface = {"a_wins": a_surf, "b_wins": b_surf, "total_matches": a_surf + b_surf}
        on_surface.update(_weighted(surface_matches))
    surface_resolved_matches = sum(
        1 for match in valid_matches if _piso_do_confronto(match) is not None
    )
    if not _cur:
        surface_status = "NOT_APPLICABLE"
        surface_reason = "current_surface_unavailable"
    elif on_surface is not None:
        surface_status = "AVAILABLE"
        surface_reason = (
            "partial_surface_resolution"
            if surface_resolved_matches < total else None
        )
    elif surface_resolved_matches == total:
        surface_status = "NONE_OBSERVED"
        surface_reason = "no_prior_head_to_head_on_surface_observed"
    else:
        surface_status = "UNAVAILABLE"
        surface_reason = "h2h_match_surface_unresolved"
    return {
        "overall": overall,
        "on_surface": on_surface,
        "surface": current_surface,
        "coverage": {
            "overall": {
                "status": "AVAILABLE", "source": f"rapidapi_{tour}_h2h_matches",
                "reason": None, "observed_matches": total,
            },
            "surface": {
                "status": surface_status, "source": f"rapidapi_{tour}_h2h_matches",
                "reason": surface_reason,
                "observed_matches": a_surf + b_surf,
                "surface_resolved_matches": surface_resolved_matches,
                "total_h2h_matches": total,
            },
        },
    }


def compute_form_from_recent(recent_matches: list, player_id: int,
                              match_date: datetime, n_matches: int = 10,
                              current_surface: Optional[str] = None, *,
                              competition_policy: Optional[dict] = None) -> dict:
    """
    Forma recente + época atual + piso, a partir dos jogos recentes da API
    (past-matches). Substitui compute_recent_form/current_season/surface_stats
    para o WTA (Sackmann partido). Devolve dict com 'form', 'season', 'surface'.
    """
    out = {"form": None, "season": None, "surface": None}
    if not recent_matches:
        return out

    jogos = []  # (data, ganhou_bool, piso, registo factual)
    for m in recent_matches:
        if not isinstance(m, dict):
            continue
        if player_id not in (m.get("player1Id"), m.get("player2Id")):
            continue
        raw = m.get("date")
        if not raw:
            continue
        try:
            d = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            continue
        if d >= match_date:
            continue
        winner = m.get("match_winner")
        ganhou = (winner == player_id) if winner is not None else None
        if ganhou is None:
            continue
        surf = str(m.get("court") or m.get("surface") or "").lower()
        jogos.append((d, ganhou, surf, m))

    if not jogos:
        return out
    jogos.sort(key=lambda x: x[0], reverse=True)

    policy_active = bool((competition_policy or {}).get("active"))

    def _record(rows):
        return competition_evidence.weighted_binary_record(
            [item[3] for item in rows],
            lambda row: (row.get("match_winner") == player_id)
            if row.get("match_winner") is not None
            else (row.get("winnerId") == player_id),
            active=policy_active,
                policy=competition_policy,
        )

    # The sample is selected first; only then are competition weights applied.
    ult = jogos[:n_matches]
    out["form"] = _record(ult)

    ano = match_date.year
    da_epoca = [item for item in jogos if item[0].year == ano]
    if da_epoca:
        out["season"] = _record(da_epoca)

    if current_surface:
        cs = current_surface.lower()
        no_piso = [item for item in jogos if cs in item[2]]
        if no_piso:
            out["surface"] = _record(no_piso)
    return out


def enrich_opponent_level_breakdown(perf: object) -> Optional[dict]:
    """Return provider rank bands plus the factual ``outside_top100`` band.

    Existing persistent caches and player sheets predate the derived band but
    already preserve ``raw``/``by_year``.  Enriching at read time makes those
    records immediately useful without refetching or rewriting history.
    """
    if not isinstance(perf, dict):
        return None
    existing = perf.get("vs_rank_level") or {}
    summary = {
        str(key): dict(value)
        for key, value in existing.items()
        if isinstance(value, dict)
    }
    raw = perf.get("raw") or perf.get("by_year") or {}
    if not isinstance(raw, dict):
        return summary or None

    total_wins = total_losses = top100_wins = top100_losses = 0
    for year_data in raw.values():
        if not isinstance(year_data, dict):
            continue
        total_cell = ((year_data.get("level") or {}).get("total") or {})
        top100_cell = ((year_data.get("rank") or {}).get("top100") or {})
        try:
            total_wins += int(total_cell.get("aw", 0) or 0)
            total_losses += int(total_cell.get("al", 0) or 0)
            top100_wins += int(top100_cell.get("aw", 0) or 0)
            top100_losses += int(top100_cell.get("al", 0) or 0)
        except (TypeError, ValueError):
            return summary or None

    outside_wins = total_wins - top100_wins
    outside_losses = total_losses - top100_losses
    outside_total = outside_wins + outside_losses
    if outside_wins >= 0 and outside_losses >= 0 and outside_total > 0:
        summary["outside_top100"] = {
            "wins": outside_wins,
            "losses": outside_losses,
            "matches": outside_total,
            "win_pct": round(100 * outside_wins / outside_total, 1),
            "source": "derived_total_minus_top100",
        }
    return summary or None


def fetch_player_perf_breakdown(tour: str, player_id: int) -> Optional[dict]:
    """
    Desempenho do jogador SEPARADO POR NÍVEL DE RANKING do adversário
    (top1/5/10/20/50/100), por ano e por piso — endpoint perf-breakdown.
    É o que permite distinguir "ganha muito contra fracos" de "ganha
    contra os melhores". Devolve um resumo AGREGADO (soma de todos os anos)
    do desempenho por patamar de ranking, ou None. Cache 7 dias.
    """
    cache_key = f"{tour}:{player_id}"
    cached = _PERF_BREAKDOWN_CACHE.get(cache_key)
    if cached is not None:
        age_hours = (datetime.now(timezone.utc) - cached["fetched_at"]).total_seconds() / 3600
        if age_hours < PERF_BREAKDOWN_CACHE_MAX_AGE_HOURS:
            data = cached["data"]
            if isinstance(data, dict):
                data = dict(data)
                enriched = enrich_opponent_level_breakdown(data)
                if enriched:
                    data["vs_rank_level"] = enriched
            return data

    persistent = _read_player_cache_entry(
        tour,
        player_id,
        "perf_breakdown",
        PERF_BREAKDOWN_CACHE_MAX_AGE_HOURS,
    )
    if persistent is not None:
        if isinstance(persistent, dict):
            persistent = dict(persistent)
            enriched = enrich_opponent_level_breakdown(persistent)
            if enriched:
                persistent["vs_rank_level"] = enriched
        _PERF_BREAKDOWN_CACHE[cache_key] = {
            "fetched_at": datetime.now(timezone.utc),
            "data": persistent,
        }
        return persistent

    if not RAPIDAPI_KEY:
        return None

    url = f"{RAPIDAPI_BASE}/{tour}/player/perf-breakdown/{player_id}"
    try:
        resp = _rapidapi_get(url)
        resp.raise_for_status()
        raw = resp.json().get("data", {})

        # Agregar 'rank' (vs top1/5/10/20/50/100) somando todos os anos.
        # Formato por ano: {ano: {"rank": {"top10": {"aw":X,"al":Y}, ...}}}
        levels = ("top1", "top5", "top10", "top20", "top50", "top100")
        agg = {lv: {"wins": 0, "losses": 0} for lv in levels}
        for year_data in (raw.values() if isinstance(raw, dict) else []):
            rank_block = (year_data or {}).get("rank", {})
            for lv in levels:
                cell = rank_block.get(lv) or {}
                agg[lv]["wins"] += cell.get("aw", 0) or 0
                agg[lv]["losses"] += cell.get("al", 0) or 0

        # Só devolve patamares com jogos, com a percentagem calculada
        summary = {}
        for lv in levels:
            w, l = agg[lv]["wins"], agg[lv]["losses"]
            total = w + l
            if total > 0:
                summary[lv] = {"wins": w, "losses": l, "matches": total,
                               "win_pct": round(100 * w / total, 1)}

        # Agregar desempenho por PISO (chave "court" por ano). Mapeamento dos
        # índices confirmado contra o vs-all-stats (01/08/2026):
        # 1=Hard(outdoor), 2=Clay, 3=Hard indoor, 4=Carpet, 5=Grass.
        court_map = {"1": "hard", "2": "clay", "3": "hard_indoor",
                     "4": "carpet", "5": "grass"}
        surf_agg = {v: {"wins": 0, "losses": 0} for v in court_map.values()}
        for year_data in (raw.values() if isinstance(raw, dict) else []):
            court_block = (year_data or {}).get("court", {})
            if not isinstance(court_block, dict):
                continue
            for idx, name in court_map.items():
                cell = court_block.get(idx)
                if isinstance(cell, dict):
                    surf_agg[name]["wins"] += cell.get("aw", 0) or 0
                    surf_agg[name]["losses"] += cell.get("al", 0) or 0

        by_surface = {}
        for name, rec in surf_agg.items():
            w, l = rec["wins"], rec["losses"]
            total = w + l
            if total > 0:
                by_surface[name] = {"wins": w, "losses": l, "matches": total,
                                    "win_pct": round(100 * w / total, 1)}

        # Desempenho por NÍVEL DE TORNEIO (chave "level" por ano). Nomes
        # diretos na API (confirmado no JSON real). Só guardamos os níveis
        # relevantes para os torneios que seguimos (250/500/1000/GS); os
        # menores (challengers/futures/cups) e o "total" são ignorados.
        level_map = {"grandSlam": "grand_slam", "masters": "masters",
                     "mainTour": "main_tour"}
        lvl_agg = {v: {"wins": 0, "losses": 0} for v in level_map.values()}
        for year_data in (raw.values() if isinstance(raw, dict) else []):
            level_block = (year_data or {}).get("level", {})
            if not isinstance(level_block, dict):
                continue
            for api_key, name in level_map.items():
                cell = level_block.get(api_key)
                if isinstance(cell, dict):
                    lvl_agg[name]["wins"] += cell.get("aw", 0) or 0
                    lvl_agg[name]["losses"] += cell.get("al", 0) or 0

        by_level = {}
        for name, rec in lvl_agg.items():
            w, l = rec["wins"], rec["losses"]
            total = w + l
            if total > 0:
                by_level[name] = {"wins": w, "losses": l, "matches": total,
                                  "win_pct": round(100 * w / total, 1)}

        # Agregado por RONDA (chave "round" por ano) — mantém os nomes reais
        # das rondas tal como vêm da API (QF, SF, F, R32, etc.). Reconstruído
        # (16/08/2026) a partir dos testes, ver nota em fetch_player_hand.
        round_agg: dict = {}
        for year_data in (raw.values() if isinstance(raw, dict) else []):
            round_block = (year_data or {}).get("round", {})
            if not isinstance(round_block, dict):
                continue
            for rnd, cell in round_block.items():
                if not isinstance(cell, dict):
                    continue
                acc = round_agg.setdefault(rnd, {"wins": 0, "losses": 0})
                acc["wins"] += cell.get("aw", 0) or 0
                acc["losses"] += cell.get("al", 0) or 0

        by_round = {}
        for rnd, rec in round_agg.items():
            w, l = rec["wins"], rec["losses"]
            total = w + l
            if total > 0:
                by_round[rnd] = {"wins": w, "losses": l, "matches": total,
                                 "win_pct": round(100 * w / total, 1)}

        data = {}
        if summary:
            data["vs_rank_level"] = summary
        if by_surface:
            data["by_surface"] = by_surface
        if by_level:
            data["by_level"] = by_level
        if by_round:
            data["by_round"] = by_round
        if isinstance(raw, dict) and raw:
            data["by_year"] = raw  # dados brutos preservados por ano (não agregados)
            data["raw"] = raw
        enriched = enrich_opponent_level_breakdown(data)
        if enriched:
            data["vs_rank_level"] = enriched
        data = data or None
        _PERF_BREAKDOWN_CACHE[cache_key] = {"fetched_at": datetime.now(timezone.utc), "data": data}
        _write_player_cache_entry(tour, player_id, "perf_breakdown", data)
        return data
    except requests.RequestException as exc:
        print(f"[aviso] falha a obter perf-breakdown ({tour}, id {player_id}): {exc}")
        return None


TOURNAMENT_RECORD_CACHE_MAX_AGE_HOURS = 24 * 7  # 7 dias (histórico muda só 1x/ano)
_TOURNAMENT_RECORD_CACHE: dict = {}


def fetch_tournament_record(tour: str, player_id: int, tournament_id: int) -> Optional[dict]:
    """
    NOVO (22/08/2026, a pedido): histórico de um jogador NUM torneio
    específico, ano a ano (endpoint tournament-record, confirmado no plano
    Pro). Capta afinidade com as condições de um evento concreto (piso,
    bolas, altitude, clima, apoio) que o ranking geral não capta.

    Devolve um resumo AGREGADO com peso pela recência (anos recentes
    contam mais), ou None. Cache 7 dias.
    Estrutura de resposta da API: {"data": [{year, wins, losses, bestRound,
    ...}, ...]}.
    """
    cache_key = f"{tour}:{player_id}:{tournament_id}"
    cached = _TOURNAMENT_RECORD_CACHE.get(cache_key)
    if cached is not None:
        age_hours = (datetime.now(timezone.utc) - cached["fetched_at"]).total_seconds() / 3600
        if age_hours < TOURNAMENT_RECORD_CACHE_MAX_AGE_HOURS:
            return cached["data"]

    persistent = _read_player_cache_entry(
        tour, player_id, f"tournament_record_{tournament_id}",
        TOURNAMENT_RECORD_CACHE_MAX_AGE_HOURS,
    )
    if persistent is not None:
        _TOURNAMENT_RECORD_CACHE[cache_key] = {
            "fetched_at": datetime.now(timezone.utc),
            "data": persistent,
        }
        return persistent

    if not RAPIDAPI_KEY:
        return None

    url = f"{RAPIDAPI_BASE}/{tour}/player/tournament-record/{player_id}/{tournament_id}"
    try:
        resp = _rapidapi_get(url)
        resp.raise_for_status()
        rows = resp.json().get("data", [])
        if not isinstance(rows, list) or not rows:
            return None

        # Agregado cru + agregado ponderado pela recência. Meia-vida de 3
        # anos (mais longa que o H2H: as condições de um torneio são
        # estáveis, mas o jogador evolui). O ano mais recente é a âncora.
        anos = [r.get("year") for r in rows if isinstance(r.get("year"), (int, float))]
        if not anos:
            return None
        ano_recente = max(anos)
        HALF_LIFE_ANOS = 3.0
        wins_cru = losses_cru = 0
        w_pond = l_pond = 0.0
        melhor_ronda_recente = None
        for r in rows:
            w = r.get("wins", 0) or 0
            l = r.get("losses", 0) or 0
            wins_cru += w
            losses_cru += l
            ano = r.get("year")
            if isinstance(ano, (int, float)):
                peso = 0.5 ** ((ano_recente - ano) / HALF_LIFE_ANOS)
                if ano == ano_recente:
                    melhor_ronda_recente = r.get("bestRound")
            else:
                peso = 0.5
            w_pond += w * peso
            l_pond += l * peso

        total_cru = wins_cru + losses_cru
        total_pond = w_pond + l_pond
        if total_cru == 0 or total_pond == 0:
            return None

        data = {
            "edicoes": len(rows),
            "wins": wins_cru,
            "losses": losses_cru,
            "win_pct_cru": round(100 * wins_cru / total_cru, 1),
            "win_pct_ponderado": round(100 * w_pond / total_pond, 1),
            "melhor_ronda_recente": melhor_ronda_recente,
            "ano_recente": ano_recente,
        }
        _TOURNAMENT_RECORD_CACHE[cache_key] = {
            "fetched_at": datetime.now(timezone.utc), "data": data,
        }
        _write_player_cache_entry(tour, player_id, f"tournament_record_{tournament_id}", data)
        return data
    except requests.RequestException as exc:
        print(f"[aviso] falha a obter tournament-record ({tour}, id {player_id}, torneio {tournament_id}): {exc}")
        return None


def get_player_id_from_ranking(tour: str, player_name: str) -> Optional[int]:
    """
    Resolve o ID matchstat de um jogador a partir do ranking oficial (que
    já traz o player_id de cada um). Necessário para chamar endpoints que
    funcionam por ID (career stats, h2h). None se não encontrar.

    CORREÇÃO (21/08/2026, a pedido — "pressão de ronda" e "nível do
    adversário" sempre sem dados no WTA): só fazia correspondência EXATA
    de nome — qualquer diferença de grafia entre o nome vindo da RapidAPI
    e o nome tal como está no ranking oficial (acentos, espaços, etc.)
    fazia falhar TODOS os dados ricos de uma vez, não só um fator. Agora
    tenta também correspondência aproximada (mesma técnica já usada em
    resolve_player_name), antes de desistir. Não ajuda se a jogadora
    estiver simplesmente fora das 101 posições carregadas — isso continua
    a ser uma limitação real de cobertura, não um bug de nome.
    """
    official = fetch_official_ranking(tour)
    if not official:
        return None
    normalized = _normalize_name(player_name)
    entry = official.get(normalized)
    if not entry:
        close = difflib.get_close_matches(normalized, official.keys(), n=1, cutoff=0.88)
        if close:
            entry = official.get(close[0])
    if not entry:
        # CORREÇÃO (23/08/2026, a pedido — WTA "pressão de ronda"/"nível
        # do adversário" ainda sem dados para nomes longos): o cutoff
        # global de 0.88 falha em nomes compostos onde falta uma parte
        # (ex: "Maria Camila Osorio Serrano" vs "Camila Osorio" no
        # ranking → score 0.65, abaixo do corte). Aqui tenta uma
        # correspondência por TOKENS: se todas as palavras do nome mais
        # curto estão contidas no mais longo (apelido + nome de guerra a
        # bater), aceita. Resolve os nomes compostos sem abrir a porta a
        # falsos positivos (exige que TODAS as palavras do lado curto
        # existam do lado longo, não só uma).
        alvo_tokens = set(normalized.split())
        if alvo_tokens:
            melhor = None
            melhor_overlap = 0
            for cand_norm in official.keys():
                cand_tokens = set(cand_norm.split())
                if not cand_tokens:
                    continue
                curto, longo = sorted((alvo_tokens, cand_tokens), key=len)
                # todas as palavras do lado curto presentes no longo, e
                # pelo menos 2 palavras em comum (evita casar só por um
                # apelido genérico)
                if curto <= longo and len(curto) >= 2:
                    overlap = len(curto)
                    if overlap > melhor_overlap:
                        melhor_overlap = overlap
                        melhor = cand_norm
            if melhor:
                entry = official.get(melhor)
    return entry.get("player_id") if entry else None


def get_player_ranking(history: pd.DataFrame, player: str) -> Optional[dict]:
    """
    Devolve {'rank', 'points', 'as_of'} com o ranking do jogador no seu
    jogo mais recente do histórico (as colunas 'winner_rank'/'loser_rank'
    e '..._rank_points' já vêm em cada jogo da TennisMyLife — não depende
    do Sackmann, que está indisponível). None se não houver dados de
    ranking válidos no jogo mais recente encontrado.
    """
    required_cols = {"winner_rank", "loser_rank", "tourney_date"}
    if history.empty or not required_cols.issubset(history.columns):
        return None

    resolved = resolve_player_name(history, player)
    if resolved is None:
        return None
    player = resolved

    played = history[(history["winner_name"] == player) | (history["loser_name"] == player)].copy()
    if played.empty:
        return None

    played["tourney_date"] = pd.to_datetime(played["tourney_date"], format="%Y%m%d", errors="coerce")
    played = played.sort_values("tourney_date")

    # B5 da auditoria (28/07/2026): se o jogo mais recente não tiver
    # ranking registado, recuamos até ao último jogo COM ranking válido
    # (até 10 jogos para trás), em vez de devolver None imediatamente.
    for _, row in played.iloc[::-1].head(10).iterrows():
        is_winner = row.get("winner_name") == player
        rank_col = "winner_rank" if is_winner else "loser_rank"
        points_col = "winner_rank_points" if is_winner else "loser_rank_points"

        rank_value = row.get(rank_col)
        if pd.isna(rank_value):
            continue

        points_value = row.get(points_col)
        return {
            "rank": int(rank_value),
            "points": int(points_value) if not pd.isna(points_value) else None,
            "as_of": str(row.get("tourney_date")),
        }
    return None


# --------------------------------------------------------------------- #
# 6. Meteorologia (Open-Meteo — gratuita, documentada, sem key)
# --------------------------------------------------------------------- #
_GEOCODE_CACHE: dict = {}


def geocode_location(place_name: str) -> Optional[dict]:
    """
    Devolve {'lat', 'lon'} para um nome de cidade/torneio, ou None.
    Cacheado em memória durante a execução — vários jogos do mesmo
    torneio partilham a mesma cidade, não vale a pena repetir o pedido
    (e reduz o risco de timeout/rate-limit por pedidos repetidos seguidos).
    """
    if place_name in _GEOCODE_CACHE:
        return _GEOCODE_CACHE[place_name]

    url = "https://geocoding-api.open-meteo.com/v1/search"
    try:
        resp = requests.get(url, params={"name": place_name, "count": 1}, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        results = resp.json().get("results")
        if not results:
            return None
        lat = results[0].get("latitude")
        lon = results[0].get("longitude")
        if lat is None or lon is None:
            # resposta malformada (sem lat/lon) — não cachear, pode ser
            # transitório; reconstruído (16/08/2026, ver fetch_player_hand)
            return None
        coords = {"lat": lat, "lon": lon}
        _GEOCODE_CACHE[place_name] = coords
        return coords
    except requests.RequestException as exc:
        print(f"[aviso] falha a geocodificar '{place_name}': {exc}")
        # não cacheamos falhas — pode ser um timeout pontual, vale a pena tentar outra vez no próximo jogo
        return None


_WEATHER_CACHE: dict = {}


def get_weather_forecast(lat: float, lon: float, match_date: "datetime") -> Optional[dict]:
    """
    Previsão para o dia do jogo (temperatura máx/mín, vento, precipitação).
    Só faz sentido para jogos ao ar livre — quem chama decide se pede isto
    consoante o piso ('I.hard' = indoor, não vale a pena pedir).
    Cacheado por (lat, lon, dia) — vários jogos no mesmo torneio/dia
    partilham a mesma previsão, não vale a pena repetir o pedido.
    """
    date_str = match_date.strftime("%Y-%m-%d")
    cache_key = (round(lat, 2), round(lon, 2), date_str)
    if cache_key in _WEATHER_CACHE:
        return _WEATHER_CACHE[cache_key]

    url = "https://api.open-meteo.com/v1/forecast"
    params = {
        "latitude": lat,
        "longitude": lon,
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum,windspeed_10m_max",
        "timezone": "UTC",
        "start_date": date_str,
        "end_date": date_str,
    }
    for attempt in (1, 2, 3):
        try:
            resp = requests.get(url, params=params, timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
            daily = resp.json().get("daily")
            if not daily or not daily.get("time"):
                return None
            result = {
                "temp_max_c": daily["temperature_2m_max"][0],
                "temp_min_c": daily["temperature_2m_min"][0],
                "precipitation_mm": daily["precipitation_sum"][0],
                "wind_max_kmh": daily["windspeed_10m_max"][0],
            }
            _WEATHER_CACHE[cache_key] = result
            return result
        except (requests.RequestException, KeyError, IndexError) as exc:
            print(f"[aviso] falha a obter meteorologia, tentativa {attempt}: {exc}")
    return None


# --------------------------------------------------------------------- #
# 4. Fixtures (fonte primária): RapidAPI / matchstat
# --------------------------------------------------------------------- #
def _load_fixtures_cache() -> dict:
    if not os.path.exists(FIXTURES_CACHE_PATH):
        return {}
    try:
        with open(FIXTURES_CACHE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}


def _save_fixtures_cache(cache: dict) -> None:
    os.makedirs(os.path.dirname(FIXTURES_CACHE_PATH), exist_ok=True)
    with open(FIXTURES_CACHE_PATH, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2, sort_keys=True)


_fixtures_cache = _load_fixtures_cache()
_fixtures_cache_dirty = False


# --------------------------------------------------------------------- #
# CHANGE-054: esta antiga fonte global por data é agora o fallback factual de
# discovery quando upcoming não produz uma resposta utilizável. O caminho
# normal continua a pedir diretamente por tournamentId para evitar ruído; o
# fallback só percorre ATP/WTA e as datas tocadas pela janela operacional.
# --------------------------------------------------------------------- #
def fetch_date_fixtures(
    date: "datetime", tour: str, *, return_status: bool = False,
):
    """
    Devolve os jogos agendados para um dia específico, para um tour
    ('atp' ou 'wta'). Por defeito preserva a API legacy (lista); com
    ``return_status=True`` distingue vazio factual de fonte indisponível.

    Usa cache local (data/fixtures_cache.json) por até
    FIXTURES_CACHE_MAX_AGE_HOURS horas, para não repetir o mesmo pedido
    nas duas execuções diárias (poupa quota do plano free, 50/dia).
    """
    global _fixtures_cache_dirty
    date_str = date.strftime("%Y-%m-%d")
    cache_key = f"{tour}:{date_str}"

    cached = _fixtures_cache.get(cache_key)
    if cached is not None:
        try:
            fetched_at = datetime.fromisoformat(cached["fetched_at"])
            age_hours = (datetime.now(timezone.utc) - fetched_at).total_seconds() / 3600
        except (TypeError, ValueError, KeyError):
            # entrada de cache corrompida — trata como cache miss em vez de
            # rebentar (16/08/2026, ver nota em fetch_player_hand)
            age_hours = None
        if age_hours is not None and age_hours < FIXTURES_CACHE_MAX_AGE_HOURS:
            print(f"[info] fixtures {cache_key} vindas da cache local (idade: {age_hours:.1f}h).")
            data = cached.get("data")
            if isinstance(data, list):
                status = {
                    "status": (
                        DISCOVERY_SUCCESS_WITH_MATCHES
                        if data else DISCOVERY_SUCCESS_EMPTY
                    ),
                    "matches": len(data),
                    "cache": "persistent_hit",
                }
                return (data, status) if return_status else data

    if not RAPIDAPI_KEY:
        print("[aviso] RAPIDAPI_KEY não definido — sem fixtures desta fonte.")
        status = {
            "status": DISCOVERY_SOURCE_UNAVAILABLE,
            "matches": 0,
            "reason_code": "MISSING_API_KEY",
            "cache": "miss",
        }
        return ([], status) if return_status else []

    url = f"{RAPIDAPI_BASE}/{tour}/fixtures/{date_str}"
    all_data: list[dict] = []
    pages_fetched = 0
    try:
        page = 1
        while True:
            params = {"page": page} if page > 1 else None
            resp = _rapidapi_get(url, params=params)
            resp.raise_for_status()
            pages_fetched += 1
            payload = resp.json()
            page_data = _discovery_rows(payload, "data")
            all_data.extend(page_data)

            if not payload.get("hasNextPage"):
                break
            page += 1
            if page > MAX_FIXTURE_PAGES:
                print(
                    f"[aviso] fixtures {cache_key}: atingido o limite de {MAX_FIXTURE_PAGES} páginas "
                    "(hasNextPage ainda true) — pode haver jogos por buscar, mas paramos para poupar quota."
                )
                break

        for match in all_data:
            match["_tour"] = tour

        _fixtures_cache[cache_key] = {
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "data": all_data,
        }
        _fixtures_cache_dirty = True
        if len(all_data) > 0:
            print(f"[info] fixtures {cache_key}: {len(all_data)} jogo(s) em {pages_fetched} pedido(s).")
        status = {
            "status": (
                DISCOVERY_SUCCESS_WITH_MATCHES
                if all_data else DISCOVERY_SUCCESS_EMPTY
            ),
            "matches": len(all_data),
            "pages": pages_fetched,
            "cache": "miss",
        }
        return (all_data, status) if return_status else all_data
    except (requests.RequestException, ValueError, TypeError) as exc:
        print(f"[aviso] falha a obter fixtures ({tour}, {date_str}): {exc}")
        reason, http_status = _discovery_error_details(exc)
        status = {
            "status": DISCOVERY_SOURCE_UNAVAILABLE,
            "matches": 0,
            "reason_code": reason,
            "cache": "miss",
        }
        if http_status is not None:
            status["http_status"] = http_status
        return ([], status) if return_status else []


def flush_fixtures_cache() -> None:
    """Grava a cache de fixtures em disco só se algo mudou nesta execução."""
    if _fixtures_cache_dirty:
        _save_fixtures_cache(_fixtures_cache)
        print(f"[info] cache de fixtures atualizada ({len(_fixtures_cache)} entradas).")


def fetch_tournament_fixtures(tournament_id: int, tour: str) -> list[dict]:
    """
    Busca TODOS os jogos de um torneio específico diretamente pelo
    tournamentId (endpoint getTournamentFixtures) — muito mais eficiente
    do que o feed global por dia, que traz ruído de torneios do mundo
    inteiro. Filtra automaticamente jogos de pares (nomes com "/") e
    jogos ainda sem data marcada (date: null).

    Usa a mesma cache de fixtures (por chave "torneio:{id}"), com o
    mesmo tempo de vida configurado (FIXTURES_CACHE_MAX_AGE_HOURS).
    """
    global _fixtures_cache_dirty
    cache_key = f"torneio:{tournament_id}"

    cached = _fixtures_cache.get(cache_key)
    if cached is not None:
        try:
            fetched_at = datetime.fromisoformat(cached["fetched_at"])
            age_hours = (datetime.now(timezone.utc) - fetched_at).total_seconds() / 3600
        except (TypeError, ValueError, KeyError):
            # entrada de cache corrompida — trata como cache miss em vez de
            # rebentar (16/08/2026, ver nota em fetch_player_hand)
            age_hours = None
        if age_hours is not None and age_hours < FIXTURES_CACHE_MAX_AGE_HOURS:
            cached_data = cached.get("data")
            if not _tournament_fixture_cache_requires_refresh(cached_data):
                print(f"[info] fixtures {cache_key} vindas da cache local (idade: {age_hours:.1f}h).")
                return cached_data
            print(
                f"[info] fixtures {cache_key}: cache de {age_hours:.1f}h "
                "ignorada porque não contém nenhum jogo futuro."
            )

    if not RAPIDAPI_KEY:
        print("[aviso] RAPIDAPI_KEY não definido — sem fixtures desta fonte.")
        return []

    url = f"{RAPIDAPI_BASE}/{tour}/fixtures/tournament/{tournament_id}"
    all_data: list[dict] = []
    page = 1
    try:
        while True:
            params = {
                "pageSize": TOURNAMENT_FIXTURES_PAGE_SIZE,
                "pageNo": page,
                "filter": "PlayerGroup:both;",
            }
            resp = _rapidapi_get(url, params=params)
            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, dict):
                # resposta com forma inesperada (ex: lista em vez de objeto)
                # — reconstruído (16/08/2026, ver nota em fetch_player_hand)
                print(f"[aviso] fixtures {cache_key}: resposta com forma inesperada, a ignorar.")
                return []
            page_data = payload.get("data", [])

            # Filtrar pares (nomes com "/") e jogos ainda sem data marcada —
            # não fazem parte da análise (só singles) nem são "elegíveis"
            # sem data para verificar a janela de antecedência.
            for match in page_data:
                if not _is_singles_fixture(match):
                    continue
                if not match.get("date"):
                    continue
                match["_tour"] = tour
                all_data.append(match)

            if not payload.get("hasNextPage"):
                break
            page += 1
            if page > MAX_FIXTURE_PAGES:
                print(f"[aviso] fixtures {cache_key}: atingido o limite de {MAX_FIXTURE_PAGES} páginas.")
                break

        _fixtures_cache[cache_key] = {
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "data": all_data,
        }
        _fixtures_cache_dirty = True
        print(f"[info] fixtures {cache_key}: {len(all_data)} jogo(s) de singles com data marcada.")
        return all_data
    except requests.RequestException as exc:
        print(f"[aviso] falha a obter fixtures do torneio {tournament_id}: {exc}")
        return []


def _eligible_tournaments_from_events(
    events: list[dict], *, return_unresolved: bool = False,
):
    """Resolve e filtra os torneios presentes numa coleção factual."""
    candidatos: dict[int, str] = {}
    for event in events:
        tournament = event.get("tournament") or {}
        tournament_id = event.get("tournamentId") or tournament.get("id")
        tour = str(event.get("_tour") or event.get("type") or "").casefold()
        if tournament_id is None or tour not in ("atp", "wta"):
            continue
        candidatos.setdefault(tournament_id, tour)

    filter_by_tour = {
        tour: {
            "candidates": sum(1 for value in candidatos.values() if value == tour),
            "accepted": 0,
            "rejected": 0,
            "metadata_unresolved": 0,
            "rejected_by_tier": {},
        }
        for tour in ("atp", "wta")
    }
    aceites: dict[int, str] = {}
    rejeitados = []
    unresolved = 0
    for tournament_id, tour in candidatos.items():
        info = get_tournament_info(tournament_id, tour)
        forced = FORCED_TOURNAMENT_IDS.get(tournament_id) == tour
        if forced or (info and info.get("tier") in ALLOWED_TOURNAMENT_TIERS):
            aceites[tournament_id] = tour
            filter_by_tour[tour]["accepted"] += 1
        else:
            filter_by_tour[tour]["rejected"] += 1
            if info is None:
                unresolved += 1
                filter_by_tour[tour]["metadata_unresolved"] += 1
            nome = (info or {}).get("name") or "torneio não identificado"
            tier = (info or {}).get("tier") or "sem informação de tier"
            rejected_by_tier = filter_by_tour[tour]["rejected_by_tier"]
            rejected_by_tier[tier] = int(rejected_by_tier.get(tier) or 0) + 1
            rejeitados.append(f"{tournament_id} {nome} ({tier})")

    _DISCOVERY_DIAGNOSTICS["tournament_filter_by_tour"] = filter_by_tour

    if rejeitados:
        limite = 10
        detalhes = "; ".join(rejeitados[:limite])
        restante = (
            f"; +{len(rejeitados) - limite} outro(s)"
            if len(rejeitados) > limite else ""
        )
        print(
            f"[info] descoberta automática: {len(rejeitados)} torneio(s) "
            f"rejeitado(s) por tier/metadata — {detalhes}{restante}"
        )

    for tournament_id, tour in FORCED_TOURNAMENT_IDS.items():
        aceites[tournament_id] = tour
    if return_unresolved:
        return aceites, unresolved
    return aceites


def discover_tracked_tournaments() -> dict[int, str]:
    """
    Descoberta automática dos torneios ATP/WTA elegíveis (substitui a
    manutenção manual de TRACKED_TOURNAMENT_IDS em config.py sempre que um
    torneio novo começa, ex: Cincinnati a seguir a Montreal/Toronto).

    Fonte: o mesmo feed "All Upcoming Matches" já usado para as odds
    embutidas (_fetch_extend_upcoming_events) — cada jogo já vem com
    tournament.id/name e o tour (atp/wta). Agrupamos por torneio e
    filtramos pelo tier via get_tournament_info() (já testada, com cache
    local — só 1 pedido por torneio NOVO, não por jogo).

    Robustez: se a descoberta falhar por qualquer razão (sem chave, feed
    vazio, ou 0 torneios elegíveis), cai para TRACKED_TOURNAMENT_IDS
    (config.py) como rede de segurança. FORCED_TOURNAMENT_IDS é sempre
    combinado com o resultado e funciona como override real de tier.
    """
    fallback = dict(TRACKED_TOURNAMENT_IDS)
    fallback.update(FORCED_TOURNAMENT_IDS)
    events = _fetch_extend_upcoming_events("all")
    if not events:
        print("[aviso] descoberta automática de torneios: feed vazio — "
              "a usar torneios manuais e forçados (config.py).")
        return fallback

    aceites = _eligible_tournaments_from_events(events)

    if not aceites:
        print("[aviso] descoberta automática: nenhum torneio no tier permitido "
              "— a usar torneios manuais (config.py).")
        aceites.update(TRACKED_TOURNAMENT_IDS)

    # Overrides explícitos não dependem de aparecer no feed global nem do
    # respetivo tier. O mecanismo fica disponível para exceções futuras; o
    # filtro final em main.py aplica a mesma exceção defensiva.
    for tid, tour in FORCED_TOURNAMENT_IDS.items():
        if tid not in aceites:
            info = get_tournament_info(tid, tour) or {}
            nome = info.get("name") or "torneio não identificado"
            tier = info.get("tier") or "tier desconhecido"
            print(f"[info] torneio forçado incluído: {tid} {nome} ({tier})")
        aceites[tid] = tour

    resumo = ", ".join(f"{tid}:{tour}" for tid, tour in aceites.items())
    print(f"[info] descoberta automática: {len(aceites)} torneio(s) elegível(is) — {resumo}")
    return aceites


def _upcoming_source_status(events: list[dict]) -> str:
    sources = _DISCOVERY_DIAGNOSTICS["discovery_sources"]
    legacy = sources.get("upcoming_legacy_all", {})
    if legacy.get("status") in {
        DISCOVERY_SUCCESS_WITH_MATCHES, DISCOVERY_SUCCESS_EMPTY,
    }:
        return legacy["status"]
    primary = [sources.get(f"upcoming_{tour}", {}) for tour in ("atp", "wta")]
    if primary and all(
        item.get("status") in {
            DISCOVERY_SUCCESS_WITH_MATCHES, DISCOVERY_SUCCESS_EMPTY,
        }
        for item in primary
    ):
        return DISCOVERY_SUCCESS_WITH_MATCHES if events else DISCOVERY_SUCCESS_EMPTY
    # Compatibilidade para testes/callers que substituem o fetch por um mock.
    if events and not any(primary):
        return DISCOVERY_SUCCESS_WITH_MATCHES
    return DISCOVERY_SOURCE_UNAVAILABLE


def _window_dates(now: Optional[datetime] = None) -> list[datetime]:
    reference = now or datetime.now(timezone.utc)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    start = reference + timedelta(hours=LOOKAHEAD_HOURS_MIN)
    end = reference + timedelta(hours=LOOKAHEAD_HOURS_MAX)
    result = []
    day = start.date()
    while day <= end.date():
        result.append(datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc))
        day += timedelta(days=1)
    return result


def _deduplicate_fixture_ids(matches: list[dict]) -> list[dict]:
    seen = set()
    result = []
    for match in matches:
        fixture_id = match.get("id")
        if fixture_id not in (None, ""):
            if fixture_id in seen:
                continue
            seen.add(fixture_id)
        result.append(match)
    return result


def _canonical_fixture_player_ids(match: dict) -> tuple[str, str] | None:
    """Return an orientation-free player pair for cross-endpoint checks."""
    player1 = match.get("player1") or {}
    player2 = match.get("player2") or {}
    first = match.get("player1Id") or player1.get("id")
    second = match.get("player2Id") or player2.get("id")
    if first in (None, "") or second in (None, ""):
        return None
    return tuple(sorted((str(first), str(second))))


def _eligible_upcoming_fixtures(
    events: list[dict], tracked: dict[int, str],
) -> list[dict]:
    """Return factual upcoming rows safe to use as missing fixture records.

    The tournament endpoint can lag behind ``all-upcoming`` (notably during
    round-robin events).  We only admit rows from an already accepted
    tournament when the event has a stable id, start time and both player ids.
    """
    fixtures = []
    for event in events:
        tournament = event.get("tournament") or {}
        tournament_id = event.get("tournamentId") or tournament.get("id")
        tour = str(event.get("_tour") or event.get("type") or "").casefold()
        if (
            event.get("id") in (None, "")
            or tracked.get(tournament_id) != tour
            or not _is_singles_fixture(event)
            or _fixture_start_utc(event) is None
            or _canonical_fixture_player_ids(event) is None
        ):
            continue
        fixture = dict(event)
        fixture["tournamentId"] = tournament_id
        fixture["_tour"] = tour
        if not fixture.get("date"):
            fixture["date"] = (
                fixture.get("startTime") or fixture.get("timeGame")
            )
        fixtures.append(fixture)
    return _deduplicate_fixture_ids(fixtures)


def _fixture_start_utc(match: dict) -> Optional[datetime]:
    value = match.get("date") or match.get("startTime") or match.get("timeGame")
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _tournament_fixture_cache_requires_refresh(
    matches: object, *, now: Optional[datetime] = None,
) -> bool:
    """Refresh active tournaments once their cached schedule is exhausted.

    A cache entry can still be younger than the global four-hour TTL after a
    semi-final has ended. Reusing that snapshot hides a newly published final.
    Empty/malformed snapshots and snapshots whose dated fixtures have all
    started are therefore refreshed immediately. A snapshot containing at
    least one future fixture keeps the normal quota-saving TTL.
    """
    if not isinstance(matches, list) or not matches:
        return True
    reference = now or datetime.now(timezone.utc)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    reference = reference.astimezone(timezone.utc)
    starts = [
        start
        for start in (
            _fixture_start_utc(match)
            for match in matches
            if isinstance(match, dict)
        )
        if start is not None
    ]
    return not starts or all(start <= reference for start in starts)


def _exclude_unresolved_downstream_fixtures(
    matches: list[dict], *, now: Optional[datetime] = None,
) -> tuple[list[dict], int]:
    """Exclude provisional later-round pairings while a prior round is pending.

    Finals feeds can expose a speculative final before the semi-final/group
    fixture that determines it has started. Exact player IDs and bookmaker
    odds do not make that downstream pairing factual. Round-robin fixtures
    sharing the same round id remain untouched.
    """
    # ``now`` is intentionally accepted for deterministic callers/tests. The
    # guard does not trust the scheduled clock as proof that the prior match
    # finished: the provider may keep an unresolved past fixture in the same
    # response, as happened in the WTA Finals incident.
    _ = now
    future_by_tournament_player: dict[tuple[str, str], list[tuple[datetime, int]]] = {}
    for match in matches:
        start = _fixture_start_utc(match)
        if start is None:
            continue
        tournament = match.get("tournamentId") or match.get("tournament_id")
        try:
            round_id = int(match.get("roundId") or match.get("round_id"))
        except (TypeError, ValueError):
            continue
        for player_id in _canonical_fixture_player_ids(match) or ():
            future_by_tournament_player.setdefault(
                (str(tournament), player_id), [],
            ).append((start, round_id))

    accepted = []
    excluded = 0
    for match in matches:
        start = _fixture_start_utc(match)
        try:
            round_id = int(match.get("roundId") or match.get("round_id"))
        except (TypeError, ValueError):
            round_id = None
        tournament = match.get("tournamentId") or match.get("tournament_id")
        provisional = False
        if start is not None and round_id in {9, 10, 12}:
            for player_id in _canonical_fixture_player_ids(match) or ():
                pending = future_by_tournament_player.get(
                    (str(tournament), player_id), [],
                )
                if any(
                    prior_start < start and prior_round != round_id
                    for prior_start, prior_round in pending
                ):
                    provisional = True
                    break
        if provisional:
            excluded += 1
        else:
            accepted.append(match)
    return accepted, excluded


def _is_singles_fixture(match: dict) -> bool:
    """Replica a regra operacional legacy: nomes com ``/`` são pares."""
    player1 = str((match.get("player1") or {}).get("name") or "")
    player2 = str((match.get("player2") or {}).get("name") or "")
    return "/" not in player1 and "/" not in player2


def _fetch_core_date_fixture_window(
    *, now: Optional[datetime] = None,
) -> tuple[list[dict], dict]:
    """Fallback factual ATP/WTA para todas as datas tocadas pela janela 72h."""
    raw_matches: list[dict] = []
    request_statuses = []
    for day in _window_dates(now):
        for tour in TOURS_TO_FOLLOW:
            matches, status = fetch_date_fixtures(
                day, tour, return_status=True,
            )
            raw_matches.extend(matches)
            request_statuses.append({
                "date": day.strftime("%Y-%m-%d"),
                "tour": tour,
                **status,
            })

    singles = [match for match in raw_matches if _is_singles_fixture(match)]
    doubles_excluded = len(raw_matches) - len(singles)
    raw_matches = _deduplicate_fixture_ids(singles)
    failed = [
        item for item in request_statuses
        if item["status"] == DISCOVERY_SOURCE_UNAVAILABLE
    ]
    if raw_matches:
        source_status = DISCOVERY_SUCCESS_WITH_MATCHES
    elif failed:
        source_status = DISCOVERY_SOURCE_UNAVAILABLE
    else:
        source_status = DISCOVERY_SUCCESS_EMPTY

    details = {
        "status": source_status,
        "matches": len(raw_matches),
        "requests": len(request_statuses),
        "successful_requests": len(request_statuses) - len(failed),
        "unavailable_requests": len(failed),
        "partial": bool(failed),
        "doubles_excluded": doubles_excluded,
        "window_hours": [LOOKAHEAD_HOURS_MIN, LOOKAHEAD_HOURS_MAX],
    }
    if failed:
        details["reason_codes"] = sorted({
            str(item.get("reason_code") or "SOURCE_UNAVAILABLE")
            for item in failed
        })
    return raw_matches, details


def _date_fixture_audit(daily, tracked, selected, stats):
    def identity(row):
        return (row.get("_tour"), str(row.get("tournamentId")), _canonical_fixture_player_ids(row))

    known = {identity(row) for row in selected}
    missing = []
    for row in _eligible_upcoming_fixtures(daily, tracked):
        key = identity(row)
        if key in known:
            continue
        known.add(key)
        missing.append({
            "tour": key[0], "tournament": key[1], "id": str(row["id"]),
            "players": [(row.get(side) or {}).get("name") for side in ("player1", "player2")],
            "start": _fixture_start_utc(row).isoformat(),
        })
    return {"source": stats, "unconfirmed": missing}


def fetch_resilient_discovery_fixtures() -> list[dict]:
    """Descobre fixtures sem tornar o feed upcoming um ponto único de falha.

    Upcoming continua a ser a fonte normal e a observação reutilizada pela
    identidade/mercado. O fallback core por data só é ativado se upcoming não
    entregar uma resposta factual completa para ATP e WTA.
    """
    _reset_discovery_diagnostics()
    events = _fetch_extend_upcoming_events("all")
    upcoming_status = _upcoming_source_status(events)
    _record_discovery_source(
        "upcoming_discovery", upcoming_status, matches=len(events),
    )

    if upcoming_status != DISCOVERY_SOURCE_UNAVAILABLE:
        if upcoming_status == DISCOVERY_SUCCESS_EMPTY:
            _DISCOVERY_DIAGNOSTICS.update({
                "discovery_selected_source": "upcoming_discovery",
                "discovery_status": DISCOVERY_SUCCESS_EMPTY,
            })
            return []
        tracked = _eligible_tournaments_from_events(events)
        all_matches = []
        for tournament_id, tour in tracked.items():
            all_matches.extend(fetch_tournament_fixtures(tournament_id, tour))
        all_matches = _deduplicate_fixture_ids(all_matches)
        tournament_fixture_ids = {
            str(match.get("id"))
            for match in all_matches
            if match.get("id") not in (None, "")
        }
        eligible_upcoming = _eligible_upcoming_fixtures(events, tracked)
        upcoming_by_id = {
            str(event.get("id")): event
            for event in events
            if event.get("id") not in (None, "")
        }
        if upcoming_by_id:
            reconciled = []
            identity_conflicts = 0
            stale_fixture_ids = 0
            missing_ids, conflicting_ids = [], []
            for match in all_matches:
                match_id = str(match.get("id") or "")
                upcoming = upcoming_by_id.get(match_id)
                if upcoming is None:
                    stale_fixture_ids += 1
                    missing_ids.append(match_id)
                    continue
                fixture_players = _canonical_fixture_player_ids(match)
                upcoming_players = _canonical_fixture_player_ids(upcoming)
                if (
                    fixture_players is not None
                    and upcoming_players is not None
                    and fixture_players != upcoming_players
                ):
                    identity_conflicts += 1
                    conflicting_ids.append(match_id)
                    continue
                reconciled.append(match)
            upcoming_only = [
                match for match in eligible_upcoming
                if str(match.get("id")) not in tournament_fixture_ids
            ]
            all_matches = _deduplicate_fixture_ids(reconciled + upcoming_only)
            _DISCOVERY_DIAGNOSTICS["upcoming_fixture_reconciliation"] = {
                "status": "HEALTHY" if not identity_conflicts else "DEGRADED",
                "accepted": len(all_matches),
                "tournament_fixtures": len(tournament_fixture_ids),
                "eligible_upcoming_fixtures": len(eligible_upcoming),
                "upcoming_only_added": len(upcoming_only),
                "stale_fixture_ids_excluded": stale_fixture_ids,
                "identity_conflicts_excluded": identity_conflicts,
                "missing_from_upcoming": missing_ids,
                "conflicting_player_ids_by_match": conflicting_ids,
            }
        if tracked and os.getenv("FENZOBOT_AUDIT_DATE_FIXTURES") == "1":
            # A daily feed can contain cancelled or superseded fixtures. Never
            # publish a daily-only pairing without current upcoming confirmation.
            diagnostics = _DISCOVERY_DIAGNOSTICS.setdefault("upcoming_fixture_reconciliation", {})
            try:
                daily, stats = _fetch_core_date_fixture_window()
                audit = _date_fixture_audit(daily, tracked, all_matches, stats)
                if audit["unconfirmed"]:
                    print(f"::warning::{len(audit['unconfirmed'])} jogos do calendario diario por confirmar.")
                diagnostics["date_check"] = audit
            except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
                diagnostics["date_check"] = {"status": "UNAVAILABLE", "reason": type(exc).__name__}
        before_guard = {str(m.get("id")) for m in all_matches}
        all_matches, provisional_excluded = _exclude_unresolved_downstream_fixtures(
            all_matches,
        )
        _DISCOVERY_DIAGNOSTICS.setdefault("upcoming_fixture_reconciliation", {})[
            "provisional_match_ids"
        ] = sorted(before_guard - {str(m.get("id")) for m in all_matches})
        _DISCOVERY_DIAGNOSTICS["provisional_fixture_guard"] = {
            "status": "HEALTHY",
            "excluded": provisional_excluded,
        }
        selected_status = (
            DISCOVERY_SUCCESS_WITH_MATCHES
            if all_matches else DISCOVERY_SUCCESS_EMPTY
        )
        _DISCOVERY_DIAGNOSTICS.update({
            "discovery_selected_source": "upcoming_discovery",
            "discovery_status": selected_status,
        })
        _DISCOVERY_DIAGNOSTICS["discovery_sources"]["upcoming_discovery"].update({
            "eligible_tournaments": len(tracked),
            "fixtures": len(all_matches),
        })
        return all_matches

    core_matches, core_status = _fetch_core_date_fixture_window()
    _record_discovery_source(
        "core_date_fixtures", core_status["status"],
        matches=core_status["matches"],
        **{
            key: value for key, value in core_status.items()
            if key not in {"status", "matches"}
        },
    )
    if core_status["status"] == DISCOVERY_SOURCE_UNAVAILABLE:
        _DISCOVERY_DIAGNOSTICS.update({
            "discovery_selected_source": None,
            "discovery_status": DISCOVERY_SOURCE_UNAVAILABLE,
        })
        return []

    eligible_tournaments, unresolved = _eligible_tournaments_from_events(
        core_matches, return_unresolved=True,
    )
    structurally_usable = [
        match for match in core_matches
        if match.get("tournamentId") not in (None, "")
        and match.get("_tour") in {"atp", "wta"}
    ]
    if core_matches and not structurally_usable:
        _DISCOVERY_DIAGNOSTICS["discovery_sources"]["core_date_fixtures"].update({
            "status": DISCOVERY_SOURCE_UNAVAILABLE,
            "reason_code": "FIXTURE_TOURNAMENT_ID_UNAVAILABLE",
        })
        _DISCOVERY_DIAGNOSTICS.update({
            "discovery_selected_source": None,
            "discovery_status": DISCOVERY_SOURCE_UNAVAILABLE,
        })
        return []
    selected = [
        match for match in core_matches
        if eligible_tournaments.get(match.get("tournamentId")) == match.get("_tour")
    ]
    selected = _deduplicate_fixture_ids(selected)
    if core_matches and not selected and unresolved:
        _DISCOVERY_DIAGNOSTICS["discovery_sources"]["core_date_fixtures"].update({
            "status": DISCOVERY_SOURCE_UNAVAILABLE,
            "reason_code": "TOURNAMENT_METADATA_UNAVAILABLE",
        })
        _DISCOVERY_DIAGNOSTICS.update({
            "discovery_selected_source": None,
            "discovery_status": DISCOVERY_SOURCE_UNAVAILABLE,
        })
        return []

    selected_status = (
        DISCOVERY_SUCCESS_WITH_MATCHES if selected else DISCOVERY_SUCCESS_EMPTY
    )
    _DISCOVERY_DIAGNOSTICS.update({
        "discovery_selected_source": "core_date_fixtures",
        "discovery_status": selected_status,
        "discovery_partial": bool(core_status.get("partial")),
    })
    _DISCOVERY_DIAGNOSTICS["discovery_sources"]["core_date_fixtures"].update({
        "eligible_tournaments": len(eligible_tournaments),
        "eligible_fixtures": len(selected),
        "metadata_unresolved_tournaments": unresolved,
        "structurally_unusable_fixtures": len(core_matches) - len(structurally_usable),
    })
    return selected


def fetch_tracked_tournament_fixtures() -> list[dict]:
    """Junta fixtures de todos os torneios elegíveis, descobertos
    automaticamente (discover_tracked_tournaments), com fallback para a
    lista manual e união permanente dos torneios forçados."""
    tracked = discover_tracked_tournaments()
    all_matches = []
    for tournament_id, tour in tracked.items():
        all_matches.extend(fetch_tournament_fixtures(tournament_id, tour))
    return all_matches


def fetch_all_upcoming_fixtures(lookahead_days: int) -> list[dict]:
    """Junta fixtures dos tours configurados (TOURS_TO_FOLLOW) para os próximos `lookahead_days` dias (incl. hoje)."""
    all_matches = []
    today = datetime.now(timezone.utc)
    for offset in range(lookahead_days):
        day = today + timedelta(days=offset)
        for tour in TOURS_TO_FOLLOW:
            day_matches = fetch_date_fixtures(day, tour)
            print(f"[diagnóstico] pedido para {day.strftime('%Y-%m-%d')} ({tour}) devolveu {len(day_matches)} jogo(s).")
            all_matches.extend(day_matches)
    return all_matches


# --- Cache local de info de torneio (tier, piso, nome) ------------------
def _load_tournament_cache() -> dict:
    if not os.path.exists(TOURNAMENT_CACHE_PATH):
        return {}
    try:
        with open(TOURNAMENT_CACHE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}


def _save_tournament_cache(cache: dict) -> None:
    os.makedirs(os.path.dirname(TOURNAMENT_CACHE_PATH), exist_ok=True)
    with open(TOURNAMENT_CACHE_PATH, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2, sort_keys=True)


_tournament_cache = _load_tournament_cache()
_tournament_cache_dirty = False


def get_tournament_info(tournament_id: int, tour: str) -> Optional[dict]:
    """
    Devolve {'name', 'tier', 'surface'} para um tournamentId, usando cache
    local sempre que possível para poupar pedidos (plano free = 50/dia).
    None se o pedido falhar e não houver nada em cache.
    """
    global _tournament_cache_dirty
    key = str(tournament_id)
    if key in _tournament_cache:
        return _tournament_cache[key]

    if not RAPIDAPI_KEY:
        return None

    url = f"{RAPIDAPI_BASE}/{tour}/tournament/info/{tournament_id}"
    try:
        resp = _rapidapi_get(url)
        resp.raise_for_status()
        data = resp.json().get("data", {})
        if not isinstance(data, dict) or not data:
            # resposta com forma inesperada ou vazia — reconstruído
            # (16/08/2026, ver nota em fetch_player_hand)
            return None
        info = {
            "name": data.get("name"),
            "tier": data.get("tier"),
            "surface": (data.get("court") or {}).get("name"),
            "country": (data.get("country") or {}).get("name"),
        }
        _tournament_cache[key] = info
        _tournament_cache_dirty = True
        return info
    except requests.RequestException as exc:
        print(f"[aviso] falha a obter info do torneio {tournament_id}: {exc}")
        return None


def flush_tournament_cache() -> None:
    """Grava a cache em disco só se algo mudou nesta execução."""
    if _tournament_cache_dirty:
        _save_tournament_cache(_tournament_cache)
        print(f"[info] cache de torneios atualizada ({len(_tournament_cache)} torneios).")


def main() -> None:
    """
    Entrada CLI para tarefas de manutenção que não fazem parte do fluxo
    normal do bot (main.py). Por agora só o pré-aquecimento da cache de
    mão WTA — ver warm_up_hand_cache.

    Uso:
        python -m src.fetch_data warm-up-hands [tour] [top_n]
        python -m src.fetch_data warm-up-hands wta 200   # (valores por defeito)
    """
    import sys as _sys
    args = _sys.argv[1:]
    if not args or args[0] != "warm-up-hands":
        print(__doc__ if __doc__ else "")
        print("Uso: python -m src.fetch_data warm-up-hands [tour=wta] [top_n=200]")
        return
    tour = args[1] if len(args) >= 2 else "wta"
    top_n = int(args[2]) if len(args) >= 3 else 200
    warm_up_hand_cache(tour, top_n)


if __name__ == "__main__":
    main()
