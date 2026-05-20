"""Slack export message search tool."""

import json
import os
import platform
import re
import subprocess
from collections import Counter
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import DataTable, Footer, Header, Input, Label, Static

load_dotenv(Path(__file__).parent / ".env")

_data_dir_env = os.environ.get("SLACK_DATA_DIR")
DATA_DIR = Path(_data_dir_env) if _data_dir_env else Path(__file__).parent / "data"


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

def load_users() -> dict[str, str]:
    path = DATA_DIR / "users.json"
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        users = json.load(f)
    return {
        u["id"]: u.get("profile", {}).get("real_name") or u.get("name", u["id"])
        for u in users
    }


def load_channels() -> dict[str, str]:
    path = DATA_DIR / "channels.json"
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        channels = json.load(f)
    return {c["id"]: c["name"] for c in channels}


def resolve_text(text: str, users: dict[str, str], channels: dict[str, str]) -> str:
    text = re.sub(
        r"<@([A-Z0-9]+)(?:\|[^>]*)?>",
        lambda m: f"@{users.get(m.group(1), m.group(1))}",
        text,
    )
    text = re.sub(
        r"<#([A-Z0-9]+)(?:\|([^>]*))?",
        lambda m: f"#{m.group(2) or channels.get(m.group(1), m.group(1))}",
        text,
    )
    text = re.sub(
        r"<(https?://[^|>]+)(?:\|([^>]*))??>",
        lambda m: m.group(2) if m.group(2) else m.group(1),
        text,
    )
    return text


def load_all_messages(users: dict[str, str], channels: dict[str, str]) -> list[dict]:
    messages = []
    for channel_dir in sorted(DATA_DIR.iterdir()):
        if not channel_dir.is_dir() or channel_dir.name.startswith("."):
            continue
        channel_name = channel_dir.name
        for json_file in sorted(channel_dir.glob("*.json")):
            try:
                with open(json_file, encoding="utf-8") as f:
                    day_messages = json.load(f)
                for msg in day_messages:
                    if msg.get("type") != "message" or msg.get("subtype"):
                        continue
                    raw_text = msg.get("text", "").strip()
                    if not raw_text:
                        continue
                    text = resolve_text(raw_text, users, channels)
                    user_id = msg.get("user", "")
                    up = msg.get("user_profile", {})
                    user_name = (
                        users.get(user_id)
                        or up.get("real_name")
                        or up.get("display_name")
                        or user_id
                        or "不明"
                    )
                    ts = float(msg.get("ts", 0))
                    dt = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
                    messages.append(
                        {
                            "channel": channel_name,
                            "date": dt,
                            "user": user_name,
                            "text": text,
                            "ts": ts,
                        }
                    )
            except Exception:
                continue
    return sorted(messages, key=lambda x: x["ts"], reverse=True)


def copy_to_clipboard(text: str) -> bool:
    try:
        system = platform.system()
        if system == "Darwin":
            subprocess.run(["pbcopy"], input=text.encode(), check=True)
        elif system == "Linux":
            subprocess.run(["xclip", "-selection", "clipboard"], input=text.encode(), check=True)
        elif system == "Windows":
            subprocess.run(["clip"], input=text.encode("cp932"), check=True)
        else:
            return False
        return True
    except Exception:
        return False


def _format_detail(msg: dict) -> str:
    return (
        f"[bold green]#{msg['channel']}[/bold green]  "
        f"[dim]{msg['date']}[/dim]  "
        f"[bold cyan]{msg['user']}[/bold cyan]\n\n"
        f"{msg['text']}"
    )


# ---------------------------------------------------------------------------
# Detail modal (full-screen message view)
# ---------------------------------------------------------------------------

class DetailModal(ModalScreen):
    CSS = """
    DetailModal {
        align: center middle;
    }
    #modal-container {
        width: 90%;
        height: 90%;
        border: thick $accent;
        background: $panel;
        padding: 1 2;
    }
    #modal-hint {
        height: 1;
        color: $text-muted;
        text-align: right;
    }
    """
    BINDINGS = [
        Binding("escape", "dismiss", "閉じる"),
        Binding("q", "dismiss", "閉じる"),
    ]

    def __init__(self, msg: dict) -> None:
        super().__init__()
        self._msg = msg

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="modal-container"):
            yield Label("[dim]Escape / q で閉じる[/dim]", id="modal-hint")
            yield Static(_format_detail(self._msg))


# ---------------------------------------------------------------------------
# Channel select modal
# ---------------------------------------------------------------------------

class ChannelSelectModal(ModalScreen):
    CSS = """
    ChannelSelectModal {
        align: center middle;
    }
    #ch-container {
        width: 60%;
        height: 80%;
        border: thick $accent;
        background: $panel;
    }
    #ch-hint {
        height: 1;
        padding: 0 1;
        color: $text-muted;
        background: $panel-darken-1;
    }
    #ch-table {
        height: 1fr;
    }
    """
    BINDINGS = [Binding("escape", "dismiss", "閉じる")]

    def __init__(self, channel_stats: list[tuple[str, int]]) -> None:
        super().__init__()
        self._stats = channel_stats

    def compose(self) -> ComposeResult:
        from textual.containers import Vertical
        with Vertical(id="ch-container"):
            yield Label(
                "チャンネルを選択  Enter: 開く  Escape: 閉じる", id="ch-hint"
            )
            yield DataTable(id="ch-table", cursor_type="row", zebra_stripes=True)

    def on_mount(self) -> None:
        table = self.query_one("#ch-table", DataTable)
        table.add_columns("チャンネル", "件数")
        for name, count in self._stats:
            table.add_row(f"#{name}", f"{count:,} 件")

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        channel_name = self._stats[event.cursor_row][0]
        self.dismiss(channel_name)


# ---------------------------------------------------------------------------
# Channel view screen
# ---------------------------------------------------------------------------

class ChannelViewScreen(Screen):
    CSS = """
    ChannelViewScreen {
        layout: vertical;
        background: $surface;
    }
    #cv-title {
        height: 1;
        padding: 0 1;
        background: $accent;
        color: $text;
        text-style: bold;
    }
    #cv-search {
        height: 3;
        border: tall $panel-lighten-2;
    }
    #cv-count {
        height: 1;
        padding: 0 1;
        color: $text-muted;
        background: $panel-darken-1;
    }
    #cv-table {
        height: 2fr;
        border: solid $panel-lighten-1;
    }
    #cv-detail-scroll {
        height: 1fr;
        border: tall $accent;
        background: $panel;
    }
    #cv-detail {
        padding: 1 2;
    }
    """
    BINDINGS = [
        Binding("escape", "app.pop_screen", "戻る", show=True),
        Binding("enter", "open_detail", "全文表示", show=True),
        Binding("f3", "copy_message", "コピー", show=True),
        Binding("f1", "toggle_dark", "テーマ切替", show=True),
    ]

    def __init__(self, channel: str, messages: list[dict]) -> None:
        super().__init__()
        self._channel = channel
        # 時系列昇順（古い順）
        self._messages = sorted(messages, key=lambda x: x["ts"])
        self._filtered: list[dict] = self._messages[:]
        self._current_idx: int = -1

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Label(
            f"#{self._channel}  —  全 {len(self._messages):,} 件  (時系列順)",
            id="cv-title",
        )
        yield Input(
            placeholder="チャンネル内を絞り込み (スペース区切りでAND)",
            id="cv-search",
        )
        yield Label("", id="cv-count")
        yield DataTable(id="cv-table", cursor_type="row", zebra_stripes=True)
        with VerticalScroll(id="cv-detail-scroll"):
            yield Static(
                "[dim]行を選択するとここに全文が表示されます  (Enter で全画面)[/dim]",
                id="cv-detail",
            )
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#cv-table", DataTable)
        table.add_columns("日時", "投稿者", "メッセージ")
        self._populate_table(self._messages)

    def _populate_table(self, messages: list[dict]) -> None:
        table = self.query_one("#cv-table", DataTable)
        table.clear()
        self._filtered = messages
        self._current_idx = -1
        for msg in messages:
            preview = msg["text"].replace("\n", " ")
            if len(preview) > 100:
                preview = preview[:100] + "…"
            table.add_row(msg["date"], msg["user"], preview)
        total = len(self._messages)
        shown = len(messages)
        if shown == total:
            self.query_one("#cv-count", Label).update(f"{total:,} 件")
        else:
            self.query_one("#cv-count", Label).update(
                f"{shown:,} 件ヒット  (全 {total:,} 件中)"
            )

    @on(Input.Changed, "#cv-search")
    def on_filter_changed(self, event: Input.Changed) -> None:
        kw = event.value.strip()
        if not kw:
            self._populate_table(self._messages)
            return
        keywords = kw.lower().split()
        filtered = [
            m for m in self._messages
            if all(k in m["text"].lower() for k in keywords)
        ]
        self._populate_table(filtered)

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        idx = event.cursor_row
        self._current_idx = idx
        if not self._filtered or idx >= len(self._filtered):
            return
        self.query_one("#cv-detail", Static).update(
            _format_detail(self._filtered[idx])
        )
        self.query_one("#cv-detail-scroll", VerticalScroll).scroll_home(animate=False)

    def action_open_detail(self) -> None:
        if self._current_idx < 0 or self._current_idx >= len(self._filtered):
            return
        self.app.push_screen(DetailModal(self._filtered[self._current_idx]))

    def action_copy_message(self) -> None:
        if self._current_idx < 0 or self._current_idx >= len(self._filtered):
            self.app.notify("コピーするメッセージを選択してください", severity="warning")
            return
        msg = self._filtered[self._current_idx]
        text = f"#{msg['channel']}  {msg['date']}  {msg['user']}\n\n{msg['text']}"
        if copy_to_clipboard(text):
            self.app.notify("クリップボードにコピーしました")
        else:
            self.app.notify("コピーに失敗しました", severity="error")


# ---------------------------------------------------------------------------
# Main search screen
# ---------------------------------------------------------------------------

class SlackSearchApp(App):
    CSS = """
    Screen {
        background: $surface;
        layout: vertical;
    }
    #search-input {
        height: 3;
        border: tall $accent;
    }
    #results-count {
        height: 1;
        padding: 0 1;
        color: $text-muted;
        background: $panel-darken-1;
    }
    #results-table {
        height: 2fr;
        border: solid $panel-lighten-1;
    }
    #detail-scroll {
        height: 1fr;
        border: tall $accent;
        background: $panel;
    }
    #detail-panel {
        padding: 1 2;
    }
    """
    BINDINGS = [
        Binding("ctrl+q", "quit", "終了"),
        Binding("escape", "focus_search", "検索欄へ", show=True),
        Binding("enter", "open_detail", "全文表示", show=True),
        Binding("f3", "copy_message", "コピー", show=True),
        Binding("f2", "open_channels", "チャンネル一覧", show=True),
        Binding("f1", "toggle_dark", "テーマ切替", show=True),
    ]

    def __init__(self) -> None:
        super().__init__()
        self._all_messages: list[dict] = []
        self._search_results: list[dict] = []
        self._current_idx: int = -1

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Input(
            placeholder="キーワード検索 (スペース区切りでAND)  |  F2: チャンネル一覧",
            id="search-input",
        )
        yield Label("読み込み中...", id="results-count")
        yield DataTable(id="results-table", cursor_type="row", zebra_stripes=True)
        with VerticalScroll(id="detail-scroll"):
            yield Static(
                "[dim]行を選択するとここにメッセージ全文が表示されます  "
                "(Enter で全画面表示)[/dim]",
                id="detail-panel",
            )
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#results-table", DataTable)
        table.add_columns("チャンネル", "日時", "投稿者", "メッセージ")
        self.load_data()

    @work(thread=True)
    def load_data(self) -> None:
        users = load_users()
        channels = load_channels()
        messages = load_all_messages(users, channels)
        self.app.call_from_thread(self._on_data_loaded, messages)

    def _on_data_loaded(self, messages: list[dict]) -> None:
        self._all_messages = messages
        self.query_one("#results-count", Label).update(
            f"全 {len(messages):,} 件を読み込み済み。キーワードを入力 / F2: チャンネル一覧。"
        )

    @on(Input.Changed, "#search-input")
    def on_search_changed(self, event: Input.Changed) -> None:
        self._do_search(event.value)

    def _do_search(self, keyword: str) -> None:
        table = self.query_one("#results-table", DataTable)
        table.clear()
        self._current_idx = -1
        self.query_one("#detail-panel", Static).update(
            "[dim]行を選択するとここにメッセージ全文が表示されます  "
            "(Enter で全画面表示)[/dim]"
        )
        kw = keyword.strip()
        if not kw:
            self.query_one("#results-count", Label).update(
                f"全 {len(self._all_messages):,} 件を読み込み済み。キーワードを入力 / F2: チャンネル一覧。"
            )
            self._search_results = []
            return
        keywords = kw.lower().split()
        results = [
            m for m in self._all_messages
            if all(k in m["text"].lower() for k in keywords)
        ]
        self._search_results = results
        self.query_one("#results-count", Label).update(
            f"{len(results):,} 件ヒット  (全 {len(self._all_messages):,} 件中)"
        )
        for msg in results:
            preview = msg["text"].replace("\n", " ")
            if len(preview) > 80:
                preview = preview[:80] + "…"
            table.add_row(msg["channel"], msg["date"], msg["user"], preview)

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        idx = event.cursor_row
        self._current_idx = idx
        if not self._search_results or idx >= len(self._search_results):
            return
        self.query_one("#detail-panel", Static).update(
            _format_detail(self._search_results[idx])
        )
        self.query_one("#detail-scroll", VerticalScroll).scroll_home(animate=False)

    def action_open_detail(self) -> None:
        if self._current_idx < 0 or self._current_idx >= len(self._search_results):
            return
        self.push_screen(DetailModal(self._search_results[self._current_idx]))

    def action_copy_message(self) -> None:
        if self._current_idx < 0 or self._current_idx >= len(self._search_results):
            self.notify("コピーするメッセージを選択してください", severity="warning")
            return
        msg = self._search_results[self._current_idx]
        text = f"#{msg['channel']}  {msg['date']}  {msg['user']}\n\n{msg['text']}"
        if copy_to_clipboard(text):
            self.notify("クリップボードにコピーしました")
        else:
            self.notify("コピーに失敗しました", severity="error")

    def action_open_channels(self) -> None:
        if not self._all_messages:
            self.notify("まだ読み込み中です。少し待ってください。", severity="warning")
            return
        counts = Counter(m["channel"] for m in self._all_messages)
        stats = sorted(counts.items())  # アルファベット順
        self.push_screen(ChannelSelectModal(stats), self._on_channel_selected)

    def _on_channel_selected(self, channel: str | None) -> None:
        if not channel:
            return
        msgs = [m for m in self._all_messages if m["channel"] == channel]
        self.push_screen(ChannelViewScreen(channel, msgs))

    def action_focus_search(self) -> None:
        self.query_one("#search-input", Input).focus()


def main() -> None:
    SlackSearchApp().run()


if __name__ == "__main__":
    main()
