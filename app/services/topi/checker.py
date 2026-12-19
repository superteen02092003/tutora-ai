"""B2 — kiểm bằng chứng bằng CODE, không bằng LLM.

Mỗi nhãn phải có `seg` hợp lệ, `quote` nằm nguyên văn trong đoạn đó (sau khi chuẩn hoá),
và người nói khớp (sự kiện học sinh -> đoạn của student, sự kiện gia sư -> tutor).
Nhãn không qua bị loại và ghi vào `check.dropped` để còn đo.
"""
import re
import unicodedata
from typing import Any, Optional

_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)
_SPACES = re.compile(r"\s+")


def normalise(text: str) -> str:
    """Chữ thường, NFC, bỏ dấu câu, gộp khoảng trắng. Giữ dấu tiếng Việt."""
    t = unicodedata.normalize("NFC", text or "").lower()
    t = _PUNCT.sub(" ", t)
    return _SPACES.sub(" ", t).strip()


def quote_in_segment(quote: str, segment_text: str) -> bool:
    q = normalise(quote)
    return bool(q) and q in normalise(segment_text)


def _speaker_ok(expected: Optional[str], actual: str) -> tuple[bool, bool]:
    """(qua, là_unknown). `unknown` cho qua nhưng được đánh dấu."""
    if expected is None:
        return True, False
    if actual == "unknown":
        return True, True
    return actual == expected, False


def check_labels(
    labels: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    *,
    kind: str,
    expected_speaker: Optional[str],
    window: int = 1,
) -> tuple[list[dict[str, Any]], list[dict[str, str]], int]:
    """Trả (nhãn giữ lại, nhãn bị loại, số nhãn qua nhờ speaker=unknown).

    `window`: cho phép quote nằm ở đoạn liền kề (máy tách câu không đều), nhưng `seg`
    được sửa về đúng đoạn chứa quote.
    """
    kept, dropped, unknown = [], [], 0
    n = len(segments)
    for i, lab in enumerate(labels):
        name = f"{kind}[{i}]"
        seg = lab.get("seg")
        quote = lab.get("quote") or ""
        if not isinstance(seg, int) or not (0 <= seg < n):
            dropped.append({"label": name, "reason": "bad_seg"})
            continue
        found = None
        for s in [seg] + [seg + d for d in range(-window, window + 1) if d]:
            if 0 <= s < n and quote_in_segment(quote, segments[s].get("text", "")):
                found = s
                break
        if found is None:
            dropped.append({"label": name, "reason": "quote_not_in_segment"})
            continue
        ok, was_unknown = _speaker_ok(expected_speaker, segments[found].get("speaker", "unknown"))
        if not ok:
            dropped.append({"label": name, "reason": "wrong_speaker"})
            continue
        unknown += was_unknown
        fixed = dict(lab)
        fixed["seg"] = found
        fixed["ts"] = segments[found].get("start", lab.get("ts"))
        kept.append(fixed)
    return kept, dropped, unknown


def homework_tasks_of(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    """Danh sách bài về nhà; nhận cả dạng cũ `homework_set` (một câu) cho kết quả đã lưu."""
    tasks = evidence.get("homework_tasks")
    if isinstance(tasks, list):
        return [t for t in tasks if isinstance(t, dict)]
    hw = evidence.get("homework_set") or {}
    if isinstance(hw, dict) and hw.get("quote"):
        return [{"seg": hw.get("seg"), "quote": hw["quote"], "task": hw["quote"], "due": None}]
    return []


def check_homework(evidence: dict[str, Any], segments: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Mỗi bài phải có câu giao bài nguyên văn của gia sư; hạn nộp phải nghe được ở đoạn đã nêu.

    Hạn không chứng minh được thì bỏ hạn (giữ bài), để báo cáo không bịa hạn.
    """
    kept: list[dict[str, Any]] = []
    dropped: list[dict[str, str]] = []
    for i, t in enumerate(homework_tasks_of(evidence)):
        ok, drop, _ = check_labels([t], segments, kind=f"homework_tasks[{i}]", expected_speaker="tutor")
        dropped += drop
        if not ok:
            continue
        task = dict(ok[0])
        task["task"] = (task.get("task") or task["quote"]).strip()
        due, due_quote, due_seg = task.get("due"), task.get("due_quote"), task.get("due_seg")
        if due:
            proof_seg = due_seg if isinstance(due_seg, int) else task["seg"]
            proof = due_quote or due
            if not (0 <= proof_seg < len(segments) and quote_in_segment(proof, segments[proof_seg].get("text", ""))):
                dropped.append({"label": f"homework_tasks[{i}].due", "reason": "quote_not_in_segment"})
                due, due_quote, due_seg = None, None, None
        task["due"], task["due_quote"], task["due_seg"] = due, due_quote, due_seg
        kept.append(task)
    return kept, dropped


_MUL = ("*", "×", "/", ":", "÷")
_ADD = ("+", "-", "−")


def operation_mismatch(wrong: str, node_name: str) -> bool:
    """k. Lỗi tính có phép toán rõ (vế sai) mà nút không phải phép đó: phép nhân/chia sai gắn vào nút chỉ có
    cộng/trừ, hoặc ngược lại. Run 2026-12-08 (Khanh và Opus): "40 × 30 = 1280" gắn vào N3.03 (cộng, trừ)."""
    lhs = (wrong or "").split("=")[0]
    if not lhs.strip():
        return False
    name = (node_name or "").lower()
    has_mul, has_add = any(w in name for w in ("nhân", "chia")), any(w in name for w in ("cộng", "trừ"))
    ops_mul = any(o in lhs for o in _MUL)
    ops_add = any(o in lhs.lstrip("-−") for o in _ADD)
    if ops_mul and not ops_add:
        return has_add and not has_mul
    if ops_add and not ops_mul:
        return has_mul and not has_add
    return False


# Decision 2026-12-18 (product owner): what Topi says the pupil does well ("Em đang làm tốt", the parent note) names
# only what they did right ON THEIR OWN: a step or a problem solved right without help, or an own mistake found and
# fixed. One more since 2026-12-19: a question that names the step they are stuck on ("sao chỗ này lại đổi dấu ạ?").
# Any other question is not: a vague one ("em không hiểu"), one that wants the answer ("bằng mấy ạ?"), and one that only
# checks what the pupil can already do ("phải không ạ?"), which is no habit either (LH6 is "hỏi khi bí") and no gap.
_TAIL = r"(?:\s+(?:ạ|à|ha|hả|nhỉ|cô|thầy|anh|chị|bạn|ơi))*$"
_CONFIRM = re.compile(r"(?:\b(?:phải|đúng)\s+(?:không|hông|ko|chưa)|\bcó phải\b.*\b(?:không|hông|ko))" + _TAIL)
_ECHO = re.compile(r"\b(?:à|hả|hở|nhỉ)" + _TAIL)
_ASK_WORD = re.compile(r"\b(?:sao|gì|nào|đâu)\b")
_STUCK = re.compile(r"\b(?:không|chưa|ko|hông|chẳng) (?:hiểu|biết|rõ)\b|\bbí\b")
_WANTS_ANSWER = re.compile(r"\b(?:đáp án|đáp số|kết quả|mấy|bao nhiêu|bằng gì|ra gì|là gì)\b|\b(?:làm|giải|tính|viết|chỉ) (?:giúp|hộ|giùm|dùm)\b")
_CHECKS_ONLY = re.compile(r"\b(?:xác nhận|cho chắc|chưa chắc|kiểm tra lại)\b")
# Words that name no step: what is left of a sentence without them says what the question is about.
_EMPTY_WORDS = frozenset("""em con cô thầy anh chị bạn gia sư mình ạ à ơi ha hả hở nhỉ vậy thế ừ dạ rồi nha nhé với đi được là thì mà ở về
của có không chưa ko hông chẳng hiểu biết rõ bí sao tại vì gì nào đâu như hỏi lại khi lúc còn cũng rất đã đang tự chủ động mạnh dạn hay
cái này kia đó đây chỗ bước phần bài câu toán làm tiếp giúp nữa ngay để phải nói giải lắm hơi vẫn thấy khó thắc mắc những các một cách
a b c d đ ý""".split())
_ASKS = re.compile(r"\b(?:em|con) (?:(?:đã|tự|chủ động|biết|mạnh dạn|hay|còn|lại|có|cũng|rất) )*(?:hỏi|xác nhận|thắc mắc)\b")
HELP_MOVES = {"hint", "correction", "gives_answer", "explains"}


def is_confirmation(text: str) -> bool:
    """A turn with a sentence that ends as a question checking what is already said: "… phải không ạ", "… đúng không
    cô", "có phải … không", "… à", "… hả". "Không" alone is also the number zero ("trừ đi thì được không"), so it
    counts only after "phải" or "đúng". "Sao lại đổi dấu hả cô" asks why: no confirmation."""
    parts = [normalise(s) for s in re.split(r"[.?!…]+", text or "")]
    return any(_CONFIRM.search(s) or (_ECHO.search(s) and not _ASK_WORD.search(s)) for s in parts)


def names_a_step(text: str) -> bool:
    """The words say WHAT the question is about ("đổi dấu", "mẫu chung"), not only that there is one."""
    return len([w for w in normalise(text).split() if w not in _EMPTY_WORDS]) >= 2


def asks_at_a_step(move: dict[str, Any]) -> bool:
    """Decision 2026-12-19: a pupil's question that names the step they are stuck on, the one kind worth praise."""
    said = normalise(move.get("quote"))
    return (move.get("actor") == "pupil" and move.get("move") == "question" and not move.get("unclear")
            and bool(_ASK_WORD.search(said) or _STUCK.search(said)) and not is_confirmation(move.get("quote"))
            and not _WANTS_ANSWER.search(said) and names_a_step(said))


def praises_a_named_question(text: str) -> bool:
    """Praise of asking that says what was asked about; "hỏi lại cho chắc" praises a confirmation."""
    return praises_a_question(text) and names_a_step(text) and not _CHECKS_ONLY.search(normalise(text))


def praises_a_question(text: str) -> bool:
    """Praise about em/con asking ("em hỏi lại về dấu", "con chủ động hỏi khi chưa hiểu")."""
    return bool(_ASKS.search(normalise(text)))


def not_on_own(chain: list[dict[str, Any]], k: int) -> Optional[str]:
    """Why pupil move k of a problem's chain is not something done right on their own; None when it is."""
    m = chain[k]
    if m.get("move") == "question" or is_confirmation(m.get("quote")):
        return "a_question"
    if m.get("correct") is not True or m.get("unclear") or m.get("independent") is False:
        return "not_right_alone"
    prev = chain[k - 1] if k else {}
    if prev.get("actor") == "tutor" and prev.get("move") in HELP_MOVES:
        return "after_help"
    return None


def check_evidence(evidence: dict[str, Any], segments: list[dict[str, Any]]) -> dict[str, Any]:
    """Áp kiểm tra lên toàn bộ evidence; trả evidence đã lọc kèm khối `check`."""
    out = dict(evidence)
    dropped: list[dict[str, str]] = []
    kept_total, unknown_total = 0, 0
    for key, speaker in (("tutor_events", "tutor"), ("pupil_events", "student"), ("flags", None)):
        kept, drop, unk = check_labels(evidence.get(key) or [], segments, kind=key, expected_speaker=speaker)
        out[key] = kept
        dropped += drop
        kept_total += len(kept)
        unknown_total += unk
    from .skill_map import by_id  # local import: the checker stays usable without the map in tests
    names = by_id()
    for i, ev in enumerate(out.get("pupil_events") or []):
        if ev.get("type") == "error" and ev.get("skill_node") in names and operation_mismatch(ev.get("wrong", ""), names[ev["skill_node"]]["name_vi"]):
            dropped.append({"label": f"pupil_events[{i}].skill_node", "reason": "operation_mismatch"})
            ev["skill_node"] = ""
    tasks, drop = check_homework(evidence, segments)
    out["homework_tasks"] = tasks
    dropped += drop
    # Trường cũ cho backend đang đọc homework_set (một câu): câu của bài đầu tiên.
    out["homework_set"] = ({"seg": tasks[0]["seg"], "quote": tasks[0]["quote"]} if tasks
                           else {"seg": None, "quote": ""})
    # Bài tập: chỉ cần khoảng đoạn hợp lệ.
    exercises = []
    for i, ex in enumerate(evidence.get("exercises") or []):
        a, b = ex.get("start_seg"), ex.get("end_seg")
        if isinstance(a, int) and isinstance(b, int) and 0 <= a <= b < len(segments):
            ex = dict(ex)
            q = ex.get("quote") or ""
            if q and not any(quote_in_segment(q, segments[s].get("text", "")) for s in range(a, b + 1)):
                # Không chứng minh được đề bài -> không tin nút kỹ năng gắn với bài này.
                dropped.append({"label": f"exercises[{i}].skill_node", "reason": "quote_not_in_segment"})
                ex["quote"], ex["skill_node"], ex["also_nodes"] = "", "", []

            def in_ex(seg: Any, quote: Any) -> bool:
                return (isinstance(seg, int) and a <= seg <= b and bool(quote)
                        and quote_in_segment(str(quote), segments[seg].get("text", "")))
            # Kỹ năng phụ: khoảnh khắc riêng phải nằm trong bài và có thật; không dùng lại khoảnh khắc của nút khác.
            also, used = [], set()
            for j, o in enumerate(ex.get("also_nodes") or []):
                if isinstance(o, dict) and in_ex(o.get("seg"), o.get("quote")) and o["seg"] not in used:
                    also.append(o)
                    used.add(o["seg"])
                else:
                    dropped.append({"label": f"exercises[{i}].also_nodes[{j}]", "reason": "no_own_moment"})
            ex["also_nodes"] = also
            # Mô tả lỗi chỉ giữ khi câu chứng minh có thật trong bài.
            if ex.get("mistake") and not in_ex(ex.get("mistake_seg"), ex.get("mistake_quote")):
                dropped.append({"label": f"exercises[{i}].mistake", "reason": "quote_not_in_segment"})
                ex["mistake"], ex["mistake_seg"], ex["mistake_quote"] = "", None, None
            exercises.append(ex)
        else:
            dropped.append({"label": f"exercises[{i}]", "reason": "bad_seg"})
    out["exercises"] = exercises
    # j. Kỹ năng dạy mới: câu giảng phải có thật ở đoạn đó.
    taught = []
    for i, t in enumerate(evidence.get("taught_today") or []):
        s = t.get("seg") if isinstance(t, dict) else None
        if isinstance(s, int) and 0 <= s < len(segments) and quote_in_segment(str(t.get("quote") or ""), segments[s].get("text", "")):
            taught.append(t)
        else:
            dropped.append({"label": f"taught_today[{i}]", "reason": "quote_not_in_segment"})
    out["taught_today"] = taught
    out["check"] = {"kept": kept_total, "dropped": dropped, "speaker_unknown": unknown_total}
    return out
