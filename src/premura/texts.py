"""The fixed texts that Premura sends to a person, in each language. Texts for the model stay in English."""

from enum import Enum
from typing import Literal

Language = Literal["en", "zh-TW"]


class Text(Enum):
    """One text in English and in Traditional Chinese as used in Taiwan. Both have the same placeholders."""

    # Errors of a request
    INPUT_TOO_LONG = ("Input exceeds configured size limit", "訊息太長，超過設定的上限。")
    EVENT_REUSED = ("Source event was reused with different input", "同一則訊息已經用不同的內容執行過。")
    EVENT_OF_ANOTHER = ("Event belongs to another principal", "這則訊息屬於另一位使用者。")
    RUN_NOT_FOUND = ("Run not found", "找不到這次執行。")
    SESSION_BUSY = (
        "Session is active in another process; retry after its lease expires",
        "另一個程序正在處理這個對話，請稍後再試。",
    )
    CHECK_OUTCOME_FIRST = (
        "External outcome is unknown; inspect the operation before starting a new run",
        "操作結果不明。請先確認結果，再重新提出要求。",
    )
    DECISION_REQUIRED = ("Approval decision required", "請先決定是否核准。")
    ANSWER_REQUIRED = ("A clarification within the input size limit is required", "請補充說明，且長度不可超過訊息上限。")
    NOT_WAITING = ("Run is not waiting for this input", "這次執行目前不需要核准或補充說明。")
    REQUEST_FAILED = ("Request failed. Check the run trace.", "處理失敗，請查看執行紀錄。")
    REQUEST_FAILED_BY = ("Request failed ({category})", "處理失敗（{category}）")
    PROMPT_EMPTY = ("The prompt is empty", "訊息是空的。")
    PROMPT_TOO_LONG = ("The prompt has more than {limit} characters", "訊息超過 {limit} 個字元。")
    ARGUMENTS_TOO_LARGE = ("The arguments of {tool} are too large to show.", "{tool} 的參數太長，無法顯示。")

    # The end of a run
    COMPLETED = ("Completed.", "已完成。")
    RUN_CANCELLED = ("Run cancelled. Already completed external actions are preserved.", "這次執行已取消。已完成的操作不會復原。")
    COMPLETED_ACTIONS = ("Completed actions: {names}.", "已完成的操作：{names}。")
    UNKNOWN_ACTIONS = (
        "Actions with an unknown result: {names}. Check them before you ask again.",
        "結果不明的操作：{names}。請先確認結果，再重新提出要求。",
    )
    APPROVAL_EXPIRED = (
        "The approval expired before the operation started. Completed actions are preserved.",
        "核准已逾時，這項操作沒有執行。已完成的操作不會復原。",
    )
    TIME_LIMIT = ("Run time budget exhausted; inspect completed actions.", "執行時間已達上限。請確認已完成的操作。")
    NO_TIME_LEFT = ("Run time budget exhausted.", "執行時間已達上限。")
    MODEL_CALL_LIMIT = (
        "Model call budget exhausted. Completed actions are preserved.",
        "模型呼叫次數已達上限。已完成的操作不會復原。",
    )
    TOOL_CALL_LIMIT = (
        "Tool call budget exhausted. Completed actions are preserved.",
        "工具呼叫次數已達上限。已完成的操作不會復原。",
    )
    CONTEXT_LIMIT = ("Context size limit reached.", "對話內容太長，已達上限。")
    OUTPUT_LIMIT = (
        "The model reached its output limit or the end of its context.",
        "模型的輸出或對話內容已達上限。",
    )
    TOOLS_CHANGED = ("Tool configuration changed; start a new run.", "工具設定已變更，請重新提出要求。")
    RUN_FAILED = ("Run failed ({category}). Inspect its event trace.", "執行失敗（{category}）。請查看執行紀錄。")
    WRITE_OVER_TIME = (
        "Run deadline interrupted a write; verify its external outcome.",
        "執行時間已達上限，中斷了一項寫入操作。請確認它的結果。",
    )
    WRITE_INTERRUPTED = ("An interrupted write requires external verification.", "一項寫入操作被中斷，請確認它的結果。")
    EARLIER_WRITE = (
        "An earlier write requires external verification before any continuation.",
        "先前有一項寫入操作的結果不明。請先確認結果，才能繼續。",
    )
    OPERATION_UNKNOWN = ("Operation {operation} needs external outcome verification.", "請確認操作 {operation} 的結果。")

    # Questions to the owner of a run
    APPROVAL = ("Approval required for {tool}.\nArguments:\n{arguments}", "{tool} 需要核准。\n參數：\n{arguments}")
    CLARIFY = ("Please clarify the tool arguments.", "請補充說明工具的參數。")
    INVALID_ARGUMENTS = ("Tool arguments do not match its schema", "工具的參數不正確，請補充說明。")
    ITEM_NOT_FOUND = ("No item has the name: {name}", "找不到這個名稱的項目：{name}")
    ITEM_UNCERTAIN = (
        "Too many items are similar to this name to check each one: {name}. Give the name exactly as Notion shows it",
        "相近的項目太多，無法逐一確認這個名稱：{name}。請提供與 Notion 完全相同的名稱。",
    )
    ITEM_AMBIGUOUS = ("More than one item has this name: {names}", "有多個項目符合這個名稱：{names}")

    # Discord
    RUN_ID = ("Run: {run}", "執行編號：{run}")
    USAGE = ("Use one of these commands: {commands}.", "請使用下列指令：{commands}。")
    STATUS_QUEUED = (
        "The run is queued. If the service restarted, use `!premura resume {run}`.",
        "這次執行正在排隊。如果服務重新啟動過，請使用 `!premura resume {run}`。",
    )
    STATUS_RUNNING = (
        "The run is running. If the service restarted, use `!premura resume {run}`.",
        "這次執行正在進行。如果服務重新啟動過，請使用 `!premura resume {run}`。",
    )
    STATUS_APPROVAL = (
        "Approval required. Use `!premura approve {run}` or `!premura cancel {run}`.",
        "需要核准。請使用 `!premura approve {run}` 核准，或使用 `!premura cancel {run}` 取消。",
    )
    STATUS_INPUT = (
        "Input required. Use `!premura answer {run} <details>`.",
        "需要補充說明。請使用 `!premura answer {run} <說明>`。",
    )
    STATUS_UNKNOWN = (
        "External outcome is unknown. Inspect the operation before retrying.",
        "操作結果不明。請先確認結果，再重試。",
    )
    STATUS_PARTIAL = ("Partially completed; inspect the tool results.", "只完成一部分，請確認工具的結果。")
    STATUS_CANCELLED = ("Cancelled.", "已取消。")
    STATUS_EXHAUSTED = ("Execution limit reached.", "已達執行上限。")
    STATUS_FAILED = ("Failed.", "執行失敗。")
    REPEAT = ("Sent again after a restart. It can be a repeat.", "服務重新啟動後再次傳送，內容可能重複。")
    INTERRUPTED = (
        "A restart interrupted this run. Use `!premura resume {run}`.",
        "服務重新啟動，中斷了這次執行。請使用 `!premura resume {run}` 繼續。",
    )
    INTERRUPTED_RUNS = (
        "A restart interrupted these runs. Use `!premura resume <run-id>`.\n{runs}",
        "服務重新啟動，中斷了這些執行。請使用 `!premura resume <執行編號>` 繼續。\n{runs}",
    )

    def __init__(self, english: str, chinese: str) -> None:
        self.english, self.chinese = english, chinese

    def of(self, language: Language, **values: object) -> str:
        """Return the text with its values. A list becomes one enumeration."""
        text, separator = (self.chinese, "、") if language == "zh-TW" else (self.english, ", ")
        shown = {name: separator.join(map(str, value)) if isinstance(value, list) else value for name, value in values.items()}

        return text.format(**shown)


def sentences(language: Language, *parts: str) -> str:
    """Join complete sentences. Chinese has no space between them."""
    return ("" if language == "zh-TW" else " ").join(parts)


# A tool result goes to the model in English. For these error codes, a person gets the text with the data of the result.
QUESTIONS = {
    "INVALID_ARGUMENTS": Text.INVALID_ARGUMENTS,
    "RELATION_NOT_FOUND": Text.ITEM_NOT_FOUND,
    "RELATION_UNCERTAIN": Text.ITEM_UNCERTAIN,
    "RELATION_AMBIGUOUS": Text.ITEM_AMBIGUOUS,
}


class UserError(ValueError):
    """An error that a transport shows to a person. Its own text is in English, for the CLI."""

    def __init__(self, text: Text, **values: object) -> None:
        super().__init__(text.of("en", **values))
        self.text, self.values = text, values

    def of(self, language: Language) -> str:
        return self.text.of(language, **self.values)
