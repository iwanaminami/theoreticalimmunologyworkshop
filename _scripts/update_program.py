#!/usr/bin/env python3
"""Convia等から出力されたプログラムJSONをJekyllのプログラム記事(.markdown)に流し込むスクリプト。

使い方:
    python3 _scripts/update_program.py /path/to/program-abstracts-4-v10.json

オプション:
    -t, --target PATH               流し込み先のMarkdownファイル
                                    (デフォルト: _posts/2026-10-01-11th-program.markdown)
    -d, --modified-at TIMESTAMP     front matterのlast_modified_atに設定する日時
                                    (例: "2026-12-09 18:30:00 +0900" または "2026-12-09")
                                    省略時は実行時の現在時刻(Asia/Tokyo)を設定
    --locale LOCALE                 読み込む言語キー (デフォルト: JSONのprimary_localeまたは"ja")
    --primary-presenter-only        複数発表者が登録されている演題で主発表者(is_primary_presenter)のみを表示
    --dry-run                       ファイルを書き換えずに生成結果のプログラム部分を標準出力へ表示
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TARGET = REPO_ROOT / "_posts" / "2026-10-01-11th-program.markdown"

PROGRAM_START_MARKER = "<!-- PROGRAM_START -->"
PROGRAM_END_MARKER = "<!-- PROGRAM_END -->"

FULLWIDTH_DIGITS_MAP = str.maketrans("０１２３４５６７８９", "0123456789")


def clean_inline_text(text: str | None) -> str:
    """改行・タブ・全角空白・連続空白を半角スペース1つに正規化する。"""
    if not text:
        return ""
    normalized = re.sub(r"[\r\n\t\u3000]+", " ", text)
    normalized = re.sub(r" {2,}", " ", normalized)
    return normalized.strip()


def normalize_session_title(title: str | None) -> str:
    """セッションタイトルの全角数字(２日目 -> 2日目 など)を半角数字に揃え、丸数字(①等)は維持する。"""
    return clean_inline_text(title).translate(FULLWIDTH_DIGITS_MAP)


def escape_markdown_bold_inner(text: str) -> str:
    """`**...**` の内部で強調が壊れないようアスタリスクをエスケープする。"""
    return text.replace("*", r"\*")


def format_time(iso_str: str | None, tz: ZoneInfo) -> str:
    """ISO8601日時文字列を指定タイムゾーンの HH:MM 形式に変換する。"""
    if not iso_str:
        return ""
    dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00")).astimezone(tz)
    return dt.strftime("%H:%M")


def format_time_range(starts_at: str | None, ends_at: str | None, tz: ZoneInfo) -> str:
    """開始・終了時刻を `HH:MM - HH:MM` (終了未定時は `HH:MM -`) に整形する。"""
    start_str = format_time(starts_at, tz)
    end_str = format_time(ends_at, tz)
    if start_str and end_str:
        return f"{start_str} - {end_str}"
    if start_str:
        return f"{start_str} -"
    return end_str


def format_japanese_date(date_str: str) -> str:
    """`YYYY-MM-DD` をゼロ埋めなしの `YYYY年M月D日` に変換する。"""
    dt = datetime.strptime(date_str, "%Y-%m-%d")
    return f"{dt.year}年{dt.month}月{dt.day}日"


def format_person(name: str | None, affiliation: str | None) -> str:
    """`氏名（所属）` (所属なしの場合は `氏名`) に整形する。"""
    clean_name = clean_inline_text(name)
    clean_aff = clean_inline_text(affiliation)
    if clean_name and clean_aff:
        return f"{clean_name}（{clean_aff}）"
    return clean_name


def extract_primary_presenter_ids(data: dict) -> dict[str, set[str]]:
    """abstract_collection から abstract_id ごとの主発表者(is_primary_presenter)のID集合を取得する。"""
    primary_map: dict[str, set[str]] = {}
    collections = data.get("abstract_collection", {}).get("collections", [])
    for col in collections:
        for abstract in col.get("abstracts", []):
            ab_id = str(abstract.get("id", ""))
            prim_ids = {
                str(author.get("id"))
                for author in abstract.get("authors", [])
                if author.get("is_primary_presenter") and author.get("id")
            }
            if ab_id and prim_ids:
                primary_map[ab_id] = prim_ids
    return primary_map


def format_member_groups(session: dict) -> list[str]:
    """将来JSONに座長情報(member_groups / hosted_by)が追加された場合に行を生成する。"""
    lines: list[str] = []
    hosted_by = clean_inline_text(session.get("hosted_by"))
    if hosted_by:
        lines.append(hosted_by)

    for group in session.get("member_groups") or []:
        if not isinstance(group, dict):
            continue
        role = clean_inline_text(
            group.get("label") or group.get("role") or group.get("name") or group.get("title") or "座長"
        )
        members = group.get("members") or []
        formatted_members = []
        for member in members:
            if isinstance(member, dict):
                aff = member.get("affiliation")
                if not aff and isinstance(member.get("affiliations"), list):
                    aff = " / ".join(a for a in member["affiliations"] if a)
                person = format_person(member.get("name"), aff)
                if person:
                    formatted_members.append(person)
        if formatted_members:
            lines.append(f"{role}：{'、'.join(formatted_members)}")
    return lines


def render_program_markdown(
    data: dict,
    locale: str | None = None,
    primary_presenter_only: bool = False,
) -> str:
    """JSONデータからプログラム本文のMarkdownを生成する。"""
    program_root = data.get("program", {})
    programs = program_root.get("programs", {})
    target_locale = locale or program_root.get("primary_locale") or "ja"
    if target_locale not in programs:
        available = ", ".join(programs.keys())
        raise ValueError(f"Locale '{target_locale}' がJSON内に見つかりません (利用可能: {available})")

    prog = programs[target_locale]
    schedule = prog.get("schedule", {})
    tz_name = schedule.get("time_zone") or "Asia/Tokyo"
    tz = ZoneInfo(tz_name)

    days = sorted(
        schedule.get("days", []),
        key=lambda d: (d.get("order_index", 0), d.get("date", "")),
    )
    slots = schedule.get("session_slots", [])
    sessions_by_id = {str(s["id"]): s for s in prog.get("sessions", [])}
    primary_presenter_ids = extract_primary_presenter_ids(data) if primary_presenter_only else {}

    blocks: list[str] = []

    for day in days:
        day_id = day.get("id")
        day_heading = f"## {format_japanese_date(day['date'])}"
        day_blocks: list[str] = [day_heading]

        day_slots = [sl for sl in slots if sl.get("day_id") == day_id]
        day_slots.sort(key=lambda sl: (sl.get("order_index", 0), sl.get("starts_at", "")))

        for slot in day_slots:
            session_id = str(slot.get("session_id", ""))
            session = sessions_by_id.get(session_id)
            if not session:
                continue

            sub_sessions = sorted(
                session.get("sub_sessions") or [],
                key=lambda sub: (sub.get("order_index", 0), sub.get("starts_at", "")),
            )

            if not sub_sessions:
                # 開会・休憩・事務連絡・懇親会・閉会など
                time_range = format_time_range(slot.get("starts_at"), slot.get("ends_at"), tz)
                title = normalize_session_title(session.get("title"))
                subtitle = clean_inline_text(session.get("subtitle"))
                label = f"{title}・{subtitle}" if (subtitle and subtitle not in title) else title
                if time_range:
                    day_blocks.append(f"{time_range}  \n{label}")
                else:
                    day_blocks.append(label)
            else:
                # 講演セッション
                title = normalize_session_title(session.get("title"))
                subtitle = clean_inline_text(session.get("subtitle"))
                heading_text = f"{title}：{subtitle}" if subtitle else title
                day_blocks.append(f"#### {heading_text}")

                for chair_line in format_member_groups(session):
                    day_blocks.append(chair_line)

                for sub in sub_sessions:
                    sub_time = format_time_range(sub.get("starts_at"), sub.get("ends_at"), tz)
                    code = clean_inline_text(str(sub["code"])) if sub.get("code") is not None else ""
                    talk_title = escape_markdown_bold_inner(clean_inline_text(sub.get("title")) or "TBA")

                    if code:
                        title_line = f"講演{code}：**{talk_title}**"
                    else:
                        title_line = f"**{talk_title}**"

                    presenters = list(sub.get("presenters") or [])
                    if primary_presenter_only and len(presenters) > 1:
                        ab_id = str(sub.get("abstract_id") or "")
                        prim_ids = primary_presenter_ids.get(ab_id, set())
                        filtered = [p for p in presenters if str(p.get("id")) in prim_ids]
                        if filtered:
                            presenters = filtered

                    presenter_lines = [
                        format_person(p.get("name"), p.get("affiliation"))
                        for p in presenters
                        if clean_inline_text(p.get("name"))
                    ]

                    lines = []
                    if sub_time:
                        lines.append(f"{sub_time}  ")
                    if presenter_lines:
                        lines.append(f"{title_line}<br>")
                        lines.append("<br>\n".join(presenter_lines))
                    else:
                        lines.append(title_line)

                    day_blocks.append("\n".join(lines))

        blocks.append("\n\n".join(day_blocks))

    return "\n\n\n".join(blocks)


def resolve_modified_timestamp(modified_at_arg: str | None) -> str:
    """`YYYY-MM-DD HH:MM:SS +0900` 形式の更新日時文字列を返す。"""
    jst = ZoneInfo("Asia/Tokyo")
    if not modified_at_arg:
        return datetime.now(jst).strftime("%Y-%m-%d %H:%M:%S %z")

    arg = modified_at_arg.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", arg):
        return f"{arg} 12:00:00 +0900"
    return arg


def update_markdown_content(existing_text: str, program_md: str, modified_ts: str) -> str:
    """既存Markdownのfront matter(last_modified_at等)とプログラム本文を更新する。"""
    fm_match = re.match(r"\A(---\r?\n)(.*?)(\r?\n---\r?\n)(.*)\Z", existing_text, flags=re.DOTALL)
    if not fm_match:
        raise ValueError("ターゲットファイルにYAML front matter (`---`) が見つかりません。")

    fm_open, fm_body, fm_close, body = fm_match.groups()

    # last_modified_at の更新（なければ date: の直後に追加）
    if re.search(r"^last_modified_at\s*:", fm_body, flags=re.MULTILINE):
        fm_body = re.sub(
            r"^last_modified_at\s*:.*$",
            f"last_modified_at: {modified_ts}",
            fm_body,
            count=1,
            flags=re.MULTILINE,
        )
    elif re.search(r"^date\s*:.*$", fm_body, flags=re.MULTILINE):
        fm_body = re.sub(
            r"^(date\s*:.*)$",
            rf"\1\nlast_modified_at: {modified_ts}",
            fm_body,
            count=1,
            flags=re.MULTILINE,
        )
    else:
        fm_body = f"{fm_body}\nlast_modified_at: {modified_ts}"

    # 準備中用の description が残っていれば公開用文言に更新
    fm_body = fm_body.replace("は決定次第掲載いたします。", "を掲載しています。")

    wrapped_program = f"{PROGRAM_START_MARKER}\n\n{program_md}\n\n{PROGRAM_END_MARKER}\n"

    # 1. すでにマーカーがある場合はマーカー間のみを置換
    marker_pattern = re.compile(
        rf"{re.escape(PROGRAM_START_MARKER)}.*?{re.escape(PROGRAM_END_MARKER)}\r?\n?",
        flags=re.DOTALL,
    )
    if marker_pattern.search(body):
        new_body = marker_pattern.sub(lambda _: wrapped_program, body, count=1)
    # 2. 初回流し込み: `## プログラム` 以降を置換
    elif re.search(r"^##\s+プログラム\b", body, flags=re.MULTILINE):
        new_body = re.sub(
            r"^##\s+プログラム\b.*\Z",
            lambda _: wrapped_program,
            body,
            count=1,
            flags=re.MULTILINE | re.DOTALL,
        )
    # 3. フォールバック: 本文内の最後の `---` 区切り線の後ろを置換
    else:
        hr_matches = list(re.finditer(r"^---\s*$", body, flags=re.MULTILINE))
        if hr_matches:
            last_hr = hr_matches[-1]
            prefix = body[: last_hr.end()].rstrip() + "\n\n"
            new_body = prefix + wrapped_program
        else:
            new_body = body.rstrip() + "\n\n" + wrapped_program

    return f"{fm_open}{fm_body}{fm_close}{new_body}"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="プログラムJSONをJekyllのプログラム用Markdownファイルに流し込みます。"
    )
    parser.add_argument(
        "json_path",
        type=Path,
        help="流し込むプログラムJSONファイルのパス (例: ~/Downloads/program-abstracts-4-v10.json)",
    )
    parser.add_argument(
        "-t",
        "--target",
        type=Path,
        default=DEFAULT_TARGET,
        help=f"対象のMarkdownファイル (デフォルト: {DEFAULT_TARGET.relative_to(REPO_ROOT)})",
    )
    parser.add_argument(
        "-d",
        "--modified-at",
        default=None,
        help='last_modified_at に設定する日時 (例: "2026-12-09 18:30:00 +0900" または "2026-12-09")',
    )
    parser.add_argument(
        "--locale",
        default=None,
        help="JSON内の言語キー (省略時は primary_locale または ja)",
    )
    parser.add_argument(
        "--primary-presenter-only",
        action="store_true",
        help="複数発表者がいる演題で主発表者(is_primary_presenter)のみを出力する",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="ファイルを更新せず、生成されるMarkdown全文を標準出力に表示する",
    )

    args = parser.parse_args()

    if not args.json_path.is_file():
        print(f"エラー: JSONファイルが見つかりません: {args.json_path}", file=sys.stderr)
        return 1
    if not args.target.is_file():
        print(f"エラー: ターゲットMarkdownが見つかりません: {args.target}", file=sys.stderr)
        return 1

    with args.json_path.open("r", encoding="utf-8") as f:
        data = json.load(f)

    program_md = render_program_markdown(
        data,
        locale=args.locale,
        primary_presenter_only=args.primary_presenter_only,
    )
    modified_ts = resolve_modified_timestamp(args.modified_at)
    existing_text = args.target.read_text(encoding="utf-8")
    updated_text = update_markdown_content(existing_text, program_md, modified_ts)

    if args.dry_run:
        sys.stdout.write(updated_text)
        return 0

    args.target.write_text(updated_text, encoding="utf-8")

    snapshot = data.get("snapshot", {})
    snap_info = f" (snapshot v{snapshot.get('number')})" if snapshot.get("number") is not None else ""
    print(f"更新完了: {args.target}")
    print(f"入力JSON: {args.json_path}{snap_info}")
    print(f"last_modified_at: {modified_ts}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
