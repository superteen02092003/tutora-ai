from pydantic import field_validator
from pydantic_settings import BaseSettings
from functools import lru_cache

class Settings(BaseSettings):
    gemini_api_key: str
    # Key RIÊNG cho tính năng lớp học
    gemini_classroom_key: str = ""
    supabase_url: str
    supabase_key: str
    supabase_dev_url: str = ""
    supabase_dev_key: str = ""
    api_key: str
    docs_username: str = "tutora-ap"
    docs_password: str
    # "BAAI/bge-m3" — tốt hơn nhưng ~570MB, dùng khi có VPS riêng
    embed_model: str = "paraphrase-multilingual-MiniLM-L12-v2"
    rag_top_k: int = 3
    rag_embedding_dim: int = 768
    env: str = "development"
    solve_model: str = "gemini-3.6-flash"
    solve_thinking_model: str = "gemini-2.5-flash-lite"
    # Topi v1 (trợ lý gia sư): gpt-6-luna (OpenAI) từ 2026-11-11, xem app/services/topi/llm.py.
    # Đổi qua env; model gemini-* vẫn chạy (khi đó nên để thinking "high").
    topi_evidence_model: str = "gpt-6-luna"
    topi_write_model: str = "gpt-6-luna"
    # /topi/run-v2: phân tích mấy lần; với 2-3 lần, lỗ hổng phải có ở ít nhất 2 lần. 1 = không bỏ phiếu.
    # Mặc định cho bên gọi không nói gì (app cũ, đặt Topi__TimeoutSeconds=400). Backend mới gửi runs=1 và
    # service_tier="flex" trong yêu cầu (Khanh 2026-12-18: một lần, dưới 5 cent một buổi). Đo 2026-12-18, so với một
    # bản bỏ phiếu 3 lần ĐỘC LẬP: một lần chọn cùng lỗ hổng chính 74% (3 lần: 70%) trên 5 buổi đã dùng để chỉnh, 83%
    # (3 lần: 77%) trên 3 buổi chưa dùng; độ đúng 0.67 (3 lần 0.70) nhưng tìm ít lỗ hổng phụ hơn (0.56 so với 0.70).
    topi_v2_runs: int = 3
    # "flex" = nửa giá, chậm hơn (buổi 2 giờ tới ~15 phút khi 5 buổi chạy cùng lúc); chỉ cho topi2_*. Mặc định thường:
    # app cũ chỉ đợi 400 giây.
    topi_v2_service_tier: str = "default"
    topi_flex_max_wait_seconds: int = 300  # một lời gọi: flex hết chỗ (429) quá lâu thì thôi đợi
    # cả buổi: quá 20 phút thì các lời gọi còn lại đi giá thường, để xong trước khi bên gọi thôi đợi (backend mới: 40 phút)
    topi_flex_request_budget_seconds: int = 1200
    topi_flex_fallback: bool = True  # rồi gọi giá thường; False = báo lỗi để chạy lại sau
    topi_v2_model: str = "gpt-6-luna"  # /topi/run-v2 (bản r12e, một bài mỗi lần gọi: TOPI_LEAN_WINDOW=1)
    topi_chat_model: str = "gpt-6-luna"
    topi_chat_style: str = "prose"  # văn xuôi tự do có mã lượt (chat.PROSE), Khanh 2026-12-12; "typed" = các ý có loại (bản cũ)
    topi_chat_read_mode: str = "problems"  # "agent" = mô hình tự đọc bằng công cụ (topi/chat_agent.py), đang thử
    topi_thinking_level: str = "high"  # chỉ dùng cho model Gemini
    openai_api_key: str = ""
    dotnet_be_url: str = "http://localhost:5166"

    @field_validator("dotnet_be_url")
    @classmethod
    def _strip_trailing_slash(cls, v: str) -> str:
        return v.rstrip("/")

    class Config:
        env_file = ".env"

@lru_cache()
def get_settings() -> Settings:
    return Settings()
