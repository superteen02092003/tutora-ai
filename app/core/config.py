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
    topi_v2_runs: int = 3  # /topi/run-v2: phân tích mấy lần; lỗ hổng phải có ở ít nhất 2 lần. 1 = không bỏ phiếu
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
