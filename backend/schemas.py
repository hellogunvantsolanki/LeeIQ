from typing import Optional, List
from pydantic import BaseModel, Field


class SubmitPatchRequest(BaseModel):
    problem_id: Optional[int] = None
    user_code: str = Field(..., max_length=65536)
    test_cases: Optional[List[dict]] = Field(None, max_length=50)
    language: Optional[str] = Field("python", max_length=32)
    user_id: Optional[str] = Field(None, max_length=128)
    username: Optional[str] = Field(None, max_length=64)
    time_seconds: Optional[int] = 0  # Ignored server-side
    elapsed_seconds: Optional[int] = None  # Ignored server-side
    time_taken: Optional[int] = None  # Ignored server-side
    active_seconds: Optional[int] = None  # Active non-idle tab seconds (telemetry only; capped <=3600s)
    session_id: Optional[str] = Field(None, max_length=64)
    access_token: Optional[str] = Field(None, max_length=4096)
    mode: Optional[str] = Field("practice", max_length=32)


class StartSessionRequest(BaseModel):
    mode: Optional[str] = Field("interview", max_length=32)
    problem_id: int = Field(..., ge=1)


class RunCodeRequest(BaseModel):
    problem_id: Optional[int] = None
    user_code: str = Field(..., max_length=65536)
    stdin: Optional[str] = Field("", max_length=32768)
    language: Optional[str] = Field("python", max_length=32)
    mode: Optional[str] = Field("practice", max_length=32)


class HintRequest(BaseModel):
    problem_id: Optional[int] = None
    user_code: Optional[str] = Field(None, max_length=65536)
    mode: Optional[str] = Field("practice", max_length=32)


class ReviewPatchRequest(BaseModel):
    problem_id: int
    user_code: str = Field(..., max_length=65536)
    language: str = Field("python", max_length=32)
    mode: Optional[str] = Field("practice", max_length=32)


class ProfileUpdateRequest(BaseModel):
    full_name: Optional[str] = Field(None, max_length=120)
    username: Optional[str] = Field(None, max_length=120)
    github_username: Optional[str] = Field(None, max_length=80)
    github: Optional[str] = Field(None, max_length=80)
    location: Optional[str] = Field(None, max_length=160)
    bio: Optional[str] = Field(None, max_length=240)
    portfolio_url: Optional[str] = Field(None, max_length=400)
    website: Optional[str] = Field(None, max_length=400)
    preferred_language: Optional[str] = Field(None, max_length=32)
    language: Optional[str] = Field(None, max_length=32)
    email: Optional[str] = Field(None, max_length=254)


class GenerateAIProblemRequest(BaseModel):
    category: Optional[str] = Field(None, max_length=64)
    difficulty: Optional[str] = Field(None, max_length=32)
    language: Optional[str] = Field(None, max_length=32)
    exclude_ids: Optional[List[int]] = Field(None, max_length=500)
