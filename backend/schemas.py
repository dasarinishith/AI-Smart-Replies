from pydantic import BaseModel, Field
from typing import List, Optional, Dict, Any

class ValidationRuleResult(BaseModel):
    rule_id: int
    rule_name: str
    passed: bool
    status: str # 'passed', 'failed', 'warning'
    details: str
    evaluated_by: str # 'python' or 'gemini'
    reply_index: Optional[int] = None

class ReplyDetail(BaseModel):
    id: int
    reply_index: int
    original_reply_text: str
    original_intent: str
    current_reply_text: str
    current_intent: str
    is_modified: bool
    suggested_reply_text: Optional[str] = None
    suggested_intent: Optional[str] = None
    suggestion_reason: Optional[str] = None
    status: str # 'valid', 'invalid', 'needs_review', 'pending'
    word_count: int
    validation_results: List[ValidationRuleResult] = []

class ConversationDetail(BaseModel):
    id: int
    dataset_id: int
    row_index: int
    original_id: Optional[str] = None
    original_chat: str
    original_response_raw: Optional[str] = None
    original_intent_raw: Optional[str] = None
    original_valid_raw: Optional[str] = None
    status: str # 'pending', 'valid', 'invalid', 'reviewed', 'approved'
    updated_at: str
    replies: List[ReplyDetail]
    conversation_rules: List[ValidationRuleResult] = []

class UpdateReplyRequest(BaseModel):
    current_reply_text: str
    current_intent: str

class UpdateConversationRepliesRequest(BaseModel):
    replies: List[UpdateReplyRequest]
    mark_approved: bool = False

class DatasetSummary(BaseModel):
    id: int
    filename: str
    uploaded_at: str
    sheet_name: str
    total_conversations: int
    status: str

class DashboardStats(BaseModel):
    total_conversations: int
    total_replies: int
    valid_replies: int
    invalid_replies: int
    pending_reviews: int
    approved_conversations: int
    valid_conversations: int = 0
    completion_percentage: float
    intent_distribution: Dict[str, int]
    rule_pass_rates: Dict[str, Dict[str, Any]]

class CorrectionSuggestion(BaseModel):
    reply_index: int
    suggested_reply_text: str
    suggested_intent: str
    reasoning: str
    word_count: int
    validation_passed: bool

class GenerateRepliesResponse(BaseModel):
    conversation_id: int
    suggestions: List[CorrectionSuggestion]
