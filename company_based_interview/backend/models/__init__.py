"""All models are imported here so that they register on Base.metadata."""
from backend.models.enums import (
    Difficulty,
    DocumentStatus,
    JobStatus,
    Level,
    QuestionStatus,
    SessionStatus,
)
from backend.models.question_bank import (
    Document,
    ExtractionJob,
    JobRole,
    Question,
    question_job_roles,
)

from backend.models.interview_setup import InterviewConfig, InterviewSession, PackageConfig

from backend.models.interview_runtime import (
    CandidateAnswer,
    InterviewEvaluation,
    InterviewReport,
    SessionQuestion,
)