from __future__ import annotations

SERVICE_NAME = "devlab_hub"

NODE_ID = "alfred"
EXECUTOR_SERVICE = "devlab"

ACTION_CLAIM = "claim"
ACTION_POST = "post"
ACTION_POLL = "poll"
ACTION_HEARTBEAT = "heartbeat"
ACTION_INTROSPECT = "introspect"
ACTION_ISSUE_TOKEN = "issue_token"
ACTION_REVOKE_TOKEN = "revoke_token"
ACTION_OWNER_INBOX = "owner_inbox"
ACTION_OWNER_JOB = "owner_job"
ACTION_OWNER_POST = "owner_post"
ACTION_OWNER_JOBS = "owner_jobs"
ACTION_OWNER_TASK = "owner_task"
ACTION_OWNER_EPIC_POST = "owner_epic_post"
ACTION_PARK = "park"

ROLE_CLIENT = "client"
ROLE_EXECUTOR = "executor"
ROLE_GATEWAY = "gateway"
ROLES = (ROLE_CLIENT, ROLE_EXECUTOR, ROLE_GATEWAY)

STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_WAITING_OWNER = "waiting_owner"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
STATUS_STOPPED = "stopped"
ACTIVE_STATUSES = (STATUS_RUNNING, STATUS_WAITING_OWNER)
TERMINAL_STATUSES = (STATUS_DONE, STATUS_FAILED, STATUS_STOPPED)
STATUSES = (STATUS_QUEUED, *ACTIVE_STATUSES, *TERMINAL_STATUSES)

TRANSITIONS: dict[str, frozenset[str]] = {
    STATUS_QUEUED: frozenset({STATUS_RUNNING, STATUS_STOPPED}),
    STATUS_RUNNING: frozenset({STATUS_WAITING_OWNER, STATUS_DONE, STATUS_FAILED, STATUS_STOPPED}),
    STATUS_WAITING_OWNER: frozenset({STATUS_RUNNING, STATUS_QUEUED, STATUS_FAILED, STATUS_STOPPED}),
    STATUS_DONE: frozenset({STATUS_QUEUED}),
    STATUS_FAILED: frozenset({STATUS_QUEUED}),
    STATUS_STOPPED: frozenset({STATUS_QUEUED}),
}

JOB_KIND_AGENT = "agent"
JOB_KIND_TEST = "test"
JOB_KINDS = (JOB_KIND_AGENT, JOB_KIND_TEST)

BASE_BRANCH_PREFIX = "base/"
WIP_BRANCH_PREFIX = "wip/"
AGENT_BRANCH_PREFIX = "agent/"
EPIC_BRANCH_PREFIX = "epic/"
ARCHIVE_BRANCH_PREFIX = "archive/"
TEST_BRANCH_PREFIX = "test/"
HEADS_REF_PREFIX = "refs/heads/"

GIT_ENV_ROLE = "DEVLAB_ROLE"
GIT_ENV_USER = "REMOTE_USER"
GIT_REPO_SUFFIX = ".git"

EVENT_TYPE_DEVLAB_JOB = "devlab_job"
EVENT_TYPES = (EVENT_TYPE_DEVLAB_JOB,)

MSG_STARTED = "started"
MSG_STEP_DONE = "step_done"
MSG_QUESTION = "question"
MSG_DONE = "done"
MSG_FAILED = "failed"
MSG_STOPPED = "stopped"
MSG_TEST_DONE = "test_done"
MSG_REQUEUE = "requeue"
MSG_STALLED = "stalled"
MSG_EXECUTOR_OFFLINE = "executor_offline"
MSG_WAITING_MODEL = "waiting_model"
MSG_DEPENDENCY_FAILED = "dependency_failed"
MSG_FIX_EXHAUSTED = "fix_exhausted"
MSG_EPIC_WAITING = "epic_waiting"
MSG_DEVIATION = "deviation"
EXECUTOR_MESSAGES = (
    MSG_STARTED,
    MSG_STEP_DONE,
    MSG_QUESTION,
    MSG_DONE,
    MSG_FAILED,
    MSG_STOPPED,
    MSG_TEST_DONE,
    MSG_REQUEUE,
    MSG_DEVIATION,
)

MSG_ANSWER = "answer"
MSG_RESUME = "resume"
MSG_STOP = "stop"
MSG_RELEASE = "release"
CLIENT_MESSAGES = (MSG_ANSWER, MSG_RESUME, MSG_STOP, MSG_RELEASE)

MESSAGE_TARGET_STATUS: dict[str, str | None] = {
    MSG_STARTED: None,
    MSG_STEP_DONE: None,
    MSG_QUESTION: STATUS_WAITING_OWNER,
    MSG_DONE: STATUS_DONE,
    MSG_FAILED: STATUS_FAILED,
    MSG_STOPPED: STATUS_STOPPED,
    MSG_TEST_DONE: STATUS_DONE,
    MSG_REQUEUE: STATUS_QUEUED,
    MSG_DEVIATION: None,
}

PAYLOAD_TOKENS = "tokens"
PAYLOAD_COST_USD = "cost_usd"
PAYLOAD_MODEL = "model"
PAYLOAD_TEXT = "text"
PAYLOAD_UNLOCK = "unlock"
PAYLOAD_EXIT_CODE = "exit_code"
PAYLOAD_DURATION_S = "duration_s"
PAYLOAD_SUMMARY = "summary"
PAYLOAD_FAILURES = "failures"
PAYLOAD_TAIL = "tail"
PAYLOAD_VIA = "via"
PAYLOAD_CRANE = "crane"
PAYLOAD_SILENT_MIN = "silent_min"
PAYLOAD_WAITED_MIN = "waited_min"
PAYLOAD_EXECUTOR_ALIVE = "executor_alive"
PAYLOAD_DEPENDENCY = "dependency"
PAYLOAD_DEPENDENCY_STATUS = "dependency_status"
VIA_TELEGRAM = "telegram"
FAILURE_NAME = "name"
FAILURE_EXCERPT = "excerpt"
SUMMARY_PASSED = "passed"
SUMMARY_FAILED = "failed"
SUMMARY_ERRORS = "errors"
SUMMARY_SKIPPED = "skipped"
SUMMARY_KEYS = (SUMMARY_PASSED, SUMMARY_FAILED, SUMMARY_ERRORS, SUMMARY_SKIPPED)

LOG_FILE_OUTPUT = "output.log"
LOG_FILE_JUNIT = "junit.xml"
LOG_FILE_STEPS = "steps.jsonl"
TEST_LOG_FILES = (LOG_FILE_OUTPUT, LOG_FILE_JUNIT)
AGENT_LOG_FILES = (LOG_FILE_STEPS,)
LOG_FILES = (*TEST_LOG_FILES, *AGENT_LOG_FILES)
STEPS_MAX_BYTES = 8 * 1024 * 1024
LOG_MAX_BYTES = 50 * 1024 * 1024
LOG_TAIL_MAX_BYTES = 64 * 1024
TEST_WAIT_MAX_S = 1800
TASK_LONG_CHARS = 1500

DIRECTION_TO_CLIENT = "client"
DIRECTION_TO_EXECUTOR = "executor"

HTTP_HEALTH_PATH = "/health"
HTTP_MCP_PATH = "/mcp"
HTTP_GIT_PREFIX = "/git/"
HTTP_API_PREFIX = "/api/"
HTTP_CLAIM_PATH = HTTP_API_PREFIX + ACTION_CLAIM
HTTP_POST_PATH = HTTP_API_PREFIX + ACTION_POST
HTTP_POLL_PATH = HTTP_API_PREFIX + ACTION_POLL
HTTP_LOG_PATH = HTTP_API_PREFIX + "log"
HTTP_HEARTBEAT_PATH = HTTP_API_PREFIX + ACTION_HEARTBEAT
HTTP_INTROSPECT_PATH = HTTP_API_PREFIX + ACTION_INTROSPECT
HTTP_CATALOG_PATH = HTTP_API_PREFIX + "catalog"
HTTP_CONNECT_PATH = "/connect"
HTTP_CHAT_PATH = "/v1/chat/completions"
HTTP_MODELS_PATH = "/v1/models"
HEADER_JOB = "X-Devlab-Job"
HEADER_SWARM_TOKEN = "X-Swarm-Token"
HEADER_SESSION = "X-Devlab-Session"

PARAM_SESSION = "session"

LEVEL_LOW = "low"
LEVEL_HIGH = "high"

DEVIATION_KINDS = frozenset({
    "step_rejected",
    "finish_rejected",
    "model_failed",
    "context_overflow",
    "stuck",
    "script_failed",
    "test_failed_red",
})

FIELD_ERROR = "error"
FIELD_MODELS = "models"
FIELD_JOB = "job"
FIELD_KINDS = "kinds"
FIELD_BUSY_BASES = "busy_bases"
FIELD_REF = "ref"
FIELD_CMD = "cmd"
FIELD_ARGS = "args"
FIELD_JOB_ID = "job_id"
FIELD_KIND = "kind"
FIELD_PAYLOAD = "payload"
FIELD_PARAMS = "params"
FIELD_ID = "id"
FIELD_LIMIT = "limit"
FIELD_STATUS = "status"
FIELD_TITLE = "title"
FIELD_QUESTION = "question"
FIELD_NOTES = "notes"
FIELD_SINCE = "since"
FIELD_OFFSET = "offset"
FIELD_TOTAL = "total"
FIELD_CURSOR = "cursor"
FIELD_MESSAGES = "messages"
FIELD_SEQ = "seq"
FIELD_BUSY = "busy"
FIELD_PARKED = "parked"
FIELD_QUEUED = "queued"
FIELD_WAITING = "waiting"
FIELD_OUTBOX = "outbox"
FIELD_JOBS = "jobs"
FIELD_PROGRESS = "progress"
FIELD_LIVE = "live"
FIELD_MODEL_STEPS = "model_steps"
FIELD_SEGMENT_TOKENS = "segment_tokens"
FIELD_ACTIVE_S = "active_s"
FIELD_REASONING_TOKENS = "reasoning_tokens"
FIELD_USAGE_KNOWN = "usage_known"
FIELD_PHASE = "phase"
FIELD_CONTEXT_TOKENS = "context_tokens"
FIELD_CONTEXT_LIMIT = "context_limit"
FIELD_FOLDS = "folds"
FIELD_EPICS = "epics"
FIELD_EPIC_TOTAL = "epic_total"
LIVE_VIEW_FIELDS = (
    FIELD_MODEL_STEPS,
    FIELD_SEGMENT_TOKENS,
    FIELD_REASONING_TOKENS,
    FIELD_CONTEXT_TOKENS,
    FIELD_CONTEXT_LIMIT,
    FIELD_FOLDS,
)
PHASE_FINISH_TESTS = "finish_tests"
PHASE_MODEL_WAIT = "model_wait"
FIELD_LIMITS = "limits"
FIELD_OK = "ok"
FIELD_NAME = "name"
FIELD_SILENCE = "silence"
FIELD_SILENCE_UNTIL = "until"
FIELD_LOCAL_DEMAND = "local_demand"
FIELD_TASK = "task"
FIELD_ROLE = "role"
FIELD_TOKEN = "token"
FIELD_ADDRESS = "address"
FIELD_URL = "url"
FIELD_STEPS = "steps"
FIELD_SLOT_WAIT = "slot_wait"
FIELD_LAST_STEP = "last_step"
FIELD_DEPS = "deps"
FIELD_MODEL = "model"
MODEL_NAME = "name"
MODEL_KIND = "kind"
MODEL_FREE = "free"
MODEL_PRICE_IN = "price_in"
MODEL_PRICE_OUT = "price_out"
MODEL_CONTEXT = "context"
MODEL_REMOTE = "remote"
MODEL_LOADED = "loaded"
LIMIT_RPD_LEFT = "rpd_left"
FIELD_USED_TODAY = "used_today"
FIELD_SHARED_USED = "shared_used"
LIMIT_PROVIDER_LEFT = "provider_left"
LIMIT_PROVIDER_LIMIT = "provider_limit"
MODEL_KIND_OPENAI = "openai"
MODEL_KIND_LLAMACPP = "llamacpp"
MODEL_GATEWAY = "gateway"
MODEL_URL = "url"
PARAM_REMARKS = "remarks"
PARAM_ATTEMPTS = "attempts"
PARAM_PROFILE = "profile"
DEFAULT_PROFILE = "executor"
PARAM_PURPOSE = "purpose"
PARAM_DEPENDS_ON = "depends_on"
PARAM_FALLBACK = "fallback"
PARAM_ORIGINAL_MODEL = "original_model"
PARAM_FIX_MODEL = "fix_model"
PARAM_FIX_OF = "fix_of"
PARAM_FIX_ROUND = "fix_round"
PARAM_EPIC = "epic"
PARAM_EPIC_INDEX = "epic_index"
PARAM_PATHS = "paths"
PARAM_EPIC_SKIP_TESTS = "epic_skip_tests"
PARAM_EPIC_LOCKED = "epic_locked"
PARAM_EPIC_RED_TESTS = "epic_red_tests"
PARAM_ARCHITECT_ANSWERS = "architect_answers"
RED_TESTS_MARKER = "Красные тесты задания (ожидаемо, озеленить следующей задаче):"
RED_TESTS_ITEM = "- "
PROFILE_TESTER = "tester"
PROFILE_ARCHITECT_ANSWER = "architect-answer"
ANSWER_REPLY = "ОТВЕТ:"
ANSWER_BAD_TEST = "ТЕСТ НЕВЕРЕН:"
ANSWER_UNKNOWN = "НЕ ПОНИМАЮ:"
EPIC_RUNNING = "running"
EPIC_WAITING_OWNER = "waiting_owner"
EPIC_STOPPED = "stopped"
EPIC_DONE = "done"
EPIC_DELETED = "deleted"
EPIC_MAX_TASK_FAILURES = 2
EPIC_MAX_TASKS = 40
TASK_GOAL = "goal"
TASK_EXAMPLE = "example"
TASK_SOURCES = "sources"
TASK_BOUNDS = "bounds"
TASK_PARTS = (TASK_GOAL, TASK_EXAMPLE, TASK_SOURCES, TASK_BOUNDS)
TASK_REQUIRED_PARTS = (TASK_GOAL, TASK_BOUNDS)
EPIC_TASK_KEYS = ("title", *TASK_PARTS, "model", "profile", "paths", "depends_on")
EPIC_MAX_ARCHITECT_ANSWERS = 2
EPIC_ARCHITECT_TAIL_CHARS = 3000
EPIC_ARCHITECT_TAIL_BYTES = 20000
EPIC_ARCHITECT_TAIL_LINES = 80
EPIC_ARCHITECT_TAIL_STEPS = 10
EPIC_ARCHITECT_STEPS_MARKER = "Ход задания (последние шаги):"
PURPOSE_FIX = "fix"
PURPOSE_DEV = "dev"
PURPOSE_BENCH = "bench"
PURPOSES = (PURPOSE_FIX, PURPOSE_DEV, PURPOSE_BENCH)
TEST_MAX_REQUEUES = 2
AGENT_MAX_REQUEUES = 2
FIX_MAX_ROUNDS = 2
FIX_PROFILE = "executor-xs"
FIX_TAIL_CHARS = 3000
DEVLAB_SLICE = "sa-home-devlab.slice"
MODEL_UNIT_PREFIX = "sa-home-devlab-model-"
DEVLAB_SLICE_CPU_WEIGHT = 10
DEVLAB_SLICE_CPU_WEIGHT_NIGHT = 100

MCP_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
MCP_SERVER_NAME = "devlab-hub"
MCP_JSONRPC = "2.0"
MCP_METHOD_INITIALIZE = "initialize"
MCP_METHOD_INITIALIZED = "notifications/initialized"
MCP_METHOD_PING = "ping"
MCP_METHOD_TOOLS_LIST = "tools/list"
MCP_METHOD_TOOLS_CALL = "tools/call"
MCP_METHOD_RESOURCES_LIST = "resources/list"
MCP_METHOD_RESOURCES_READ = "resources/read"

TOOL_MODELS = "devlab_models"
TOOL_PROJECT_ADD = "devlab_project_add"
TOOL_PROJECTS = "devlab_projects"
TOOL_SUBMIT = "devlab_submit"
TOOL_TEST = "devlab_test"
TOOL_TEST_LOG = "devlab_test_log"
TOOL_LIST = "devlab_list"
TOOL_STATUS = "devlab_status"
TOOL_INBOX = "devlab_inbox"
TOOL_ACK = "devlab_ack"
TOOL_ANSWER = "devlab_answer"
TOOL_RESUME = "devlab_resume"
TOOL_STOP = "devlab_stop"
TOOL_RELEASE = "devlab_release"
TOOL_REVIEW = "devlab_review"
TOOL_REVIEWS = "devlab_reviews"
TOOL_EPIC_SUBMIT = "devlab_epic_submit"
TOOL_EPIC = "devlab_epic"
TOOL_EPIC_RESUME = "devlab_epic_resume"
TOOL_EPIC_STOP = "devlab_epic_stop"
TOOL_EPIC_DELETE = "devlab_epic_delete"

RESOURCE_TASK_TEMPLATE = "devlab://task-template"
RESOURCE_USAGE = "devlab://usage"

TOKEN_PREFIX = "dlh_"
MCP_CLIENT_NAME = "devlab"

REVIEW_ACCEPTED = "accepted"
REVIEW_ACCEPTED_WITH_FIXES = "accepted_with_fixes"
REVIEW_RESUMED_WITH_STEP_LIST = "resumed_with_step_list"
REVIEW_REDONE = "redone"
REVIEW_ABANDONED = "abandoned"
REVIEW_VERDICTS = (
    REVIEW_ACCEPTED,
    REVIEW_ACCEPTED_WITH_FIXES,
    REVIEW_RESUMED_WITH_STEP_LIST,
    REVIEW_REDONE,
    REVIEW_ABANDONED,
)

ISSUE_LOOP = "loop"
ISSUE_MISSED_CASE = "missed_case"
ISSUE_UNHANDLED_ERROR = "unhandled_error"
ISSUE_DEBUG_LEFTOVER = "debug_leftover"
ISSUE_COMMENTS = "comments"
ISSUE_RULES = "rules"
ISSUE_SCOPE = "scope"
ISSUE_TASK_SPEC = "task_spec"
ISSUE_ENV = "env"
REVIEW_ISSUE_TAGS = (
    ISSUE_LOOP,
    ISSUE_MISSED_CASE,
    ISSUE_UNHANDLED_ERROR,
    ISSUE_DEBUG_LEFTOVER,
    ISSUE_COMMENTS,
    ISSUE_RULES,
    ISSUE_SCOPE,
    ISSUE_TASK_SPEC,
    ISSUE_ENV,
)

FIELD_VERDICT = "verdict"
FIELD_ISSUES = "issues"
FIELD_TAG = "tag"
FIELD_NOTE = "note"
FIELD_FIX_COMMIT = "fix_commit"
FIELD_TESTS = "tests"
FIELD_RESUMES = "resumes"
FIELD_TITLE = "title"
FIELD_REVIEWED = "reviewed"
FIELD_BASE_BRANCH = "base_branch"
