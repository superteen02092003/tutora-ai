"""B3 — báo cáo phụ huynh viết CHỈ từ bằng chứng đã kiểm (session-report v4, lần gọi 2).

Dòng thời lượng do code tính ("86/90 phút"), mô hình không viết. Mỗi câu ghi `cites`
(id bằng chứng); code loại cite không tồn tại.

Bài về nhà (findings HW-ONE, HW-NONE, ZALO-DUE, ZALO-LEN của toptutor-main, 2026-11-18):
mỗi bài là một id hw1, hw2…; code chặn báo cáo bỏ sót bài hoặc hạn nộp (gọi lại một lần,
rồi tự ghép từ danh sách bài); không nghe thấy bài về nhà thì KHÔNG nói "không có bài tập",
mà nói chưa ghi nhận. Mỗi trường Zalo 100–160 ký tự, code không để quá 200.
"""
import json
import re
from typing import Any, Optional

from .checker import homework_tasks_of, normalise
from .llm import generate_json

# Không nghe thấy câu giao bài: không khẳng định là không có bài (HW-NONE).
NO_HW = "Bản ghi chưa ghi nhận bài tập về nhà; phụ huynh hỏi gia sư nếu cần."
ZALO_TARGET, ZALO_MAX = 160, 200

SYSTEM = """Bạn là trợ lý của gia sư TopTutor. Đầu vào là DANH SÁCH BẰNG CHỨNG đã kiểm của một buổi học toán 1 kèm 1 (bài tập, sự kiện của gia sư và học sinh, câu giao bài về nhà). Viết báo cáo CHỈ từ danh sách này. Không thêm điều gì không có trong danh sách.

QUY TẮC:
- Không chép đề bài; viết cụ thể dạng bài đã học. Không nhắc buổi trước. Không khẳng định tiến bộ dài hạn. Không thông tin nhạy cảm. Không viết tắt. Gọi "con" khi viết cho phụ huynh. Không dùng từ chỉ giới tính.
- Mỗi trường có mảng "cites" gồm id bằng chứng làm căn cứ (vd "X1", "P3", "T5", "hw").
- homework: nêu MỌI bài về nhà (mọi id hw1, hw2, …) và hạn nộp của bài nào có hạn (trường "due"), cites gồm MỌI id hw. Nếu danh sách không có id hw nào thì ghi đúng "{NO_HW}"
- tutor_notes (gia sư sẽ sửa trước khi gửi; KHÔNG viết chữ "Bản nháp"): một điều con làm tốt và một điều con cần luyện tiếp, từ bằng chứng. Nếu danh sách có lỗ hổng ưu tiên (id G1, G2), "điều cần luyện tiếp" PHẢI là G1, nói bằng lời phụ huynh hiểu (tên kỹ năng, không mã), và cites có "G1"; zalo.notes cũng nêu G1. Không có căn cứ thì ghi đúng "Không có nhận xét thêm."
- Câu trích nghe vô nghĩa (máy nghe sai, ví dụ "chép tám file") thì không chép lại; nói theo ý đã rõ, hoặc bỏ qua.
- Không viết dòng thời lượng, không viết chân trang: hệ thống tự thêm.
- zalo: ba trường content, homework, notes; mỗi trường 1–2 câu hoàn chỉnh, 100–160 ký tự, không bao giờ quá 160; văn bản thuần, không markdown, không ký hiệu toán, không emoji, không xuống dòng. zalo.homework giữ MỌI hạn nộp.

Schema: {"lesson_content": {"text": "", "cites": []}, "homework": {"text": "", "cites": []}, "tutor_notes": {"text": "", "cites": []}, "zalo": {"content": "", "homework": "", "notes": ""}}"""


UNCLEAR = "[KHÔNG RÕ]"


def unclear_segs(segments: Optional[list[dict[str, Any]]]) -> set[int]:
    """Đoạn máy không chắc (cờ `unclear`, hoặc chữ bắt đầu bằng [KHÔNG RÕ]): không làm căn cứ cho báo cáo
    phụ huynh. Run 2026-12-07 (toptutor-main): "chép tám file ở phần ngày 2 tháng 12" lọt vào báo cáo."""
    return {i for i, s in enumerate(segments or [])
            if s.get("unclear") or str(s.get("text") or "").lstrip().upper().startswith(UNCLEAR)}


def gap_items(gaps: Optional[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Một hai lỗ hổng ưu tiên (độ tin cậy vừa hoặc cao) cho phần nhận xét; lỗi một lần ("low") không
    bao giờ tới phụ huynh. Run 2026-12-07: nhận xét không nhắc lỗ hổng nào Topi tìm ra (GAP-NOTE)."""
    top = [g for g in gaps or [] if g.get("confidence", "medium") != "low" and not g.get("far_below")][:2]
    return [{"id": f"G{i+1}", "type": "gap", "skill": g.get("title", ""), "seg": g.get("seg"),
             "quote": g.get("quote", ""), "mistake": g.get("mistake", "")} for i, g in enumerate(top)]


def evidence_items(evidence: dict[str, Any], segments: Optional[list[dict[str, Any]]] = None,
                   gaps: Optional[list[dict[str, Any]]] = None) -> list[dict[str, Any]]:
    """Đánh id ổn định: X* bài tập, T* sự kiện gia sư, P* sự kiện học sinh, hw câu giao bài, G* lỗ hổng
    ưu tiên. Sự kiện trên đoạn không rõ bị bỏ (id các mục còn lại giữ nguyên)."""
    bad = unclear_segs(segments)
    items = [dict(ex, id=ex.get("id") or f"X{i+1}") for i, ex in enumerate(evidence.get("exercises") or [])
             if ex.get("start_seg") not in bad]
    items += [dict(ev, id=f"T{i+1}") for i, ev in enumerate(evidence.get("tutor_events") or []) if ev.get("seg") not in bad]
    items += [dict(ev, id=f"P{i+1}") for i, ev in enumerate(evidence.get("pupil_events") or []) if ev.get("seg") not in bad]
    items += gap_items(gaps)
    for i, t in enumerate(homework_tasks_of(evidence)):
        heard = t.get("seg") not in bad
        items.append({"id": f"hw{i+1}", "type": "homework_given", "seg": t.get("seg"),
                      "quote": t.get("quote") if heard else "",
                      "task": t.get("task") if heard else "một bài gia sư giao (bản ghi chưa nghe rõ nội dung)",
                      "due": t.get("due")})
    return items


def quality_line(duration_sec: Optional[int], booked_min: Optional[int]) -> Optional[str]:
    if not duration_sec:
        return None
    mins = round(duration_sec / 60)
    return f"{mins}/{booked_min} phút" if booked_min else f"{mins} phút"


# i. Mã bằng chứng nội bộ (G1, P14, P2-X3, X3, T5, hw1) không bao giờ hiện cho gia sư hay phụ huynh.
# Run 2026-12-07: "Con cần ưu tiên G1: luyện đổi đơn vị…" ở 2/5 tin Zalo.
_IDS = re.compile(r"\s*\(?\b(?:P\d+-X\d+|[GPTX]\d+|hw\d+)\b\)?\s*:?", re.IGNORECASE)


def has_ids(text: str) -> bool:
    return bool(_IDS.search(text or ""))


def strip_ids(text: str) -> str:
    out = _IDS.sub(" ", text or "")
    out = re.sub(r"\b(ưu tiên)\s+(?=[,.;:]|$)", r"\1", out)
    return " ".join(out.split()).replace(" ,", ",").replace(" .", ".")


def _strip_draft(text: str) -> str:
    """Bỏ chữ "Bản nháp:" mô hình tự thêm vào đầu (run 2026-12-07, U4D)."""
    t = text.lstrip()
    for head in ("Bản nháp:", "Bản nháp -", "BẢN NHÁP:"):
        if t.startswith(head):
            return t[len(head):].lstrip()
    return text


def _clean(raw: dict[str, Any], ids: set[str]) -> dict[str, Any]:
    raw = dict(raw)  # never change the model's answer in place
    for key in ("lesson_content", "homework", "tutor_notes"):
        part = dict(raw[key]) if isinstance(raw.get(key), dict) else {"text": str(raw.get(key) or ""), "cites": []}
        part["text"] = _strip_draft(str(part.get("text") or ""))
        part["cites"] = [c for c in part.get("cites") or [] if c in ids]
        raw[key] = part
    zalo = raw.get("zalo") if isinstance(raw.get("zalo"), dict) else {}
    raw["zalo"] = {k: _strip_draft(" ".join(str(zalo.get(k) or "").split())) for k in ("content", "homework", "notes")}
    return raw


def problems(raw: dict[str, Any], tasks: list[dict[str, Any]], has_gap: bool = False) -> list[str]:
    """Những lỗi code bắt được trong một bản báo cáo; rỗng = qua."""
    out: list[str] = []
    if has_gap and "G1" not in (raw["tutor_notes"].get("cites") or []):
        out.append("tutor_notes không nêu lỗ hổng ưu tiên G1")
    texts = [raw[k].get("text", "") for k in ("lesson_content", "homework", "tutor_notes")] + list(raw["zalo"].values())
    if any(has_ids(t) for t in texts):
        out.append("chữ gửi gia sư hoặc phụ huynh có mã nội bộ (G1, P3, hw1…): chỉ để trong cites, không viết vào chữ")
    hw_ids = [f"hw{i+1}" for i in range(len(tasks))]
    cited = set(raw["homework"].get("cites") or [])
    missing = [h for h in hw_ids if h not in cited]
    if missing:
        out.append("homework thiếu bài " + ", ".join(missing))
    for i, t in enumerate(tasks):
        due = t.get("due")
        if not due:
            continue
        if normalise(due) not in normalise(raw["homework"].get("text", "")):
            out.append(f"homework thiếu hạn nộp của hw{i+1} ({due})")
        if normalise(due) not in normalise(raw["zalo"].get("homework", "")):
            out.append(f"zalo.homework thiếu hạn nộp của hw{i+1} ({due})")
    for k, v in raw["zalo"].items():
        if len(v) > ZALO_TARGET:
            out.append(f"zalo.{k} dài {len(v)} ký tự, tối đa {ZALO_TARGET}")
    return out


def homework_from_tasks(tasks: list[dict[str, Any]]) -> str:
    """Câu bài về nhà ghép bằng code khi mô hình hai lần bỏ sót bài hoặc hạn."""
    parts = [t["task"] + (f" (hạn {t['due']})" if t.get("due") else "") for t in tasks]
    return "Bài về nhà: " + "; ".join(parts) + "."


def shorten(text: str, limit: int = ZALO_MAX) -> str:
    """Cắt ở cuối câu gần nhất trong giới hạn; không có thì ở khoảng trắng, thêm "…"."""
    if len(text) <= limit:
        return text
    head = text[:limit]
    end = max(head.rfind(". "), head.rfind("! "), head.rfind("? "))
    if end >= limit // 2:
        return head[: end + 1]
    return head[: head.rfind(" ", 0, limit - 1)].rstrip(" ,;") + "…"


async def write(client, *, model: str, evidence: dict[str, Any], duration_sec: Optional[int],
                booked_min: Optional[int], segments: Optional[list[dict[str, Any]]] = None,
                gaps: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
    items = evidence_items(evidence, segments, gaps)
    tasks = homework_tasks_of(evidence)
    ids = {it["id"] for it in items}
    has_gap = "G1" in ids
    system = SYSTEM.replace("{NO_HW}", NO_HW)
    prompt = "Bằng chứng:\n" + json.dumps(items, ensure_ascii=False)
    raw = _clean(await generate_json(client, model=model, feature="topi_report", system=system,
                                     prompt=prompt, temperature=0.3), ids)
    found = problems(raw, tasks, has_gap)
    check = "ok"
    if found:
        # Gọi lại một lần, nêu đúng lỗi.
        retry = prompt + "\n\nBản trước bị chặn vì: " + "; ".join(found) + ". Viết lại, sửa đúng các lỗi này."
        raw = _clean(await generate_json(client, model=model, feature="topi_report", system=system,
                                         prompt=retry, temperature=0.2), ids)
        found = problems(raw, tasks, has_gap)
        check = "retried"
    if tasks and any("homework" in f for f in found):
        # Lần hai vẫn sót: ghép từ danh sách bài đã kiểm, không để phụ huynh thiếu bài.
        text = homework_from_tasks(tasks)
        raw["homework"] = {"text": text, "cites": [f"hw{i+1}" for i in range(len(tasks))]}
        raw["zalo"]["homework"] = shorten(text)
        check = "composed"
    if not tasks:
        raw["homework"] = {"text": NO_HW, "cites": []}
        raw["zalo"]["homework"] = NO_HW
    # Lưới cuối: dù mô hình vẫn viết mã nội bộ, chữ ra ngoài không bao giờ chứa nó.
    for k in ("lesson_content", "homework", "tutor_notes"):
        raw[k]["text"] = strip_ids(raw[k].get("text", ""))
    raw["zalo"] = {k: shorten(strip_ids(v)) for k, v in raw["zalo"].items()}
    raw["homework_check"] = check
    raw["quality_line"] = quality_line(duration_sec, booked_min)
    return raw
