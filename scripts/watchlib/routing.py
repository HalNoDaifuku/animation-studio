"""通知の送り先(職種ごとのDiscordチャンネル)を決める。

ルール(職種ごとに分けて送る):
  1. 通知の本文(SNSの投稿、サイトの差分で増えた行)に、職種のキーワードがある職種だけに送る。
     職種の除外語を含む職種には送らない。
  2. 本文から職種が分からない通知は、全職種には送らず、種別のチャンネル → fallback(未分類)へ送る。
     ただし、監視URLに roles を書いた(職種専用のページ)場合は、その職種へ送る。
  3. 職種の候補は、監視URLの roles(空なら common.yaml の全職種)。会社の roles は、その会社だけ
     除外語を調整したいときの上書きに使う。就活サイトなど(portal)も、common.yaml の
     company_types.<種別>.route_like_studio が true なら、アニメ会社と同じように職種で分ける
     (false なら、会社の roles を書いたときだけ職種で分け、書いていなければ種別のチャンネルへ送る)。
  4. 職種 → チャンネルは config/discord.yaml の channels.roles。未設定の職種があれば fallback へ
  5. 同じチャンネルに複数の職種が割り当てられていても、1回しか送らない
  6. サイト監視で AI要約の「職種:」の行があるとき(ai.yaml の summary.route_by_ai)は、1〜3 の代わりに、
     AIが選んだ職種へ送る(targets_from_ai_roles)。AIが使えない・職種の行がないときは、1〜3 のまま。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .config import Config, company_role_entries, role_exclude_words

_ASCII_WORD = re.compile(r"[A-Za-z0-9 ._+\-]+")


def keyword_in_text(keyword: str, text: str) -> bool:
    """日本語は部分一致。英数字だけの語(TA, VFX, 3DCG など)は、前後が英数字でないときだけ一致。

    「TA」が「data」や「STAFF」に一致しないようにするため。
    """
    if not keyword:
        return False
    if _ASCII_WORD.fullmatch(keyword):
        pattern = r"(?<![A-Za-z0-9])" + re.escape(keyword) + r"(?![A-Za-z0-9])"
        return re.search(pattern, text, re.IGNORECASE) is not None
    return keyword in text


def mask_ignored(text: str, words: list[str]) -> str:
    """ignore_words(別の職種の言い方)を本文から消す。大文字小文字は区別しない。"""
    for w in sorted((w for w in words if w), key=len, reverse=True):   # 長い語から(「3DCGエフェクト」を「CGエフェクト」より先に)
        text = re.sub(re.escape(w), " ", text, flags=re.IGNORECASE)
    return text


def match_roles(text: str, entries: list[dict], job_roles: dict) -> list[str]:
    """本文に、職種のキーワードがあり、その職種の除外語がないもの。

    職種の ignore_words(例: エフェクト作画の「3DCGエフェクト」)は、その職種の判定のときだけ本文から消してから、
    キーワードを探す。除外語と違い、同じ本文にほかの言い方で本物の募集があれば、その職種にも送る。
    """
    matched: list[str] = []
    for entry in entries:
        role = job_roles.get(entry["id"])
        if not role:
            continue
        seen = mask_ignored(text, role.get("ignore_words") or [])
        if not any(keyword_in_text(k, seen) for k in role.get("keywords") or []):
            continue
        if any(keyword_in_text(w, text) for w in role_exclude_words(job_roles, entry)):
            continue
        matched.append(entry["id"])
    return matched


def pick_roles(
    cfg: Config,
    company: dict,
    *,
    hint_roles: list[str] | None = None,
    text: str | None = None,
) -> list[str]:
    """通知の対象になる職種IDのリスト。"""
    own = {e["id"]: e for e in company_role_entries(company)}   # 会社ごとの除外語の調整つきの職種
    ctype = company.get("type", "studio")
    if ctype == "studio" or (cfg.common.get("company_types") or {}).get(ctype, {}).get("route_like_studio"):
        entries = [own.get(rid) or {"id": rid, "exclude_words": {}} for rid in cfg.job_roles]
        for rid, e in own.items():                               # 辞書にない職種IDも残す(検査でエラーになる)
            if rid not in cfg.job_roles:
                entries.append(e)
    else:
        entries = list(own.values())                             # 就活サイトなど(portal)は、roles を書いたときだけ職種で分ける
    if hint_roles:
        entries = [e for e in entries if e["id"] in hint_roles]
    if text:
        matched = match_roles(text, entries, cfg.job_roles)
        if matched:
            return matched
    # 職種が分からない通知: 職種専用のページ(roles 指定あり)ならその職種、そうでなければ職種なし(→ fallback)
    return [e["id"] for e in entries] if hint_roles else []


@dataclass
class Target:
    channel_id: str
    roles: list[str] = field(default_factory=list)
    is_fallback: bool = False


def effective_type(cfg: Config, company: dict) -> str:
    """送り先を決めるときの種別。route_like_studio の種別(portal など)は、アニメ会社(studio)として扱う。"""
    ctype = company.get("type") or "studio"
    types = (getattr(cfg, "common", None) or {}).get("company_types") or {}
    return "studio" if (types.get(ctype) or {}).get("route_like_studio") else ctype


def targets_from_ai_roles(cfg: Config, company: dict, hint_roles: list[str] | None, ai_roles: list[str] | None) -> list[Target] | None:
    """AIが選んだ職種(要約の「職種:」の行)から、送り先を作る。使わないときは None(キーワードの結果のまま)。

    - ai_roles が None(職種の行がない・名前がリストにない): None
    - 候補は、監視URLの roles(職種専用のページ)があればそれだけ、なければ全職種。候補にない職種は無視する
    - 「なし」(空のリスト): 職種専用でないページは、種別のチャンネル → fallback へ。職種専用のページは None(その職種の全部へ)
    - 職種専用のページで、AIの職種が候補に1つもなければ None
    """
    if ai_roles is None:
        return None
    ctype = effective_type(cfg, company)
    if not ai_roles:
        return None if hint_roles else resolve_channels([], cfg.discord_channels, ctype)
    candidates = set(hint_roles) if hint_roles else set(cfg.job_roles)
    picked = [r for r in ai_roles if r in candidates]
    if not picked:
        return None
    return resolve_channels(picked, cfg.discord_channels, ctype)


def resolve_channels(role_ids: list[str], discord_channels: dict, company_type: str | None = None) -> list[Target]:
    """職種IDのリストを、送り先チャンネルにする(重複なし)。

    職種が無い・職種にチャンネルが無い通知は、会社の type のチャンネル → fallback の順で送る。
    """
    role_map = discord_channels.get("roles") or {}
    fallback = (discord_channels.get("types") or {}).get(company_type or "studio") or discord_channels.get("fallback")
    targets: dict[str, Target] = {}
    unmapped: list[str] = []
    for rid in role_ids:
        cid = role_map.get(rid)
        if cid:
            targets.setdefault(cid, Target(cid)).roles.append(rid)
        else:
            unmapped.append(rid)
    if (unmapped or not role_ids) and fallback:
        t = targets.setdefault(fallback, Target(fallback, is_fallback=True))
        t.roles.extend(unmapped)
    return list(targets.values())
