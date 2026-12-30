"""SCALE — national student org website backend."""
from fastapi import FastAPI, APIRouter, HTTPException, Depends, Request, UploadFile, File, Response
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
from pg_shim import PGClient
import os
import re
import base64
import secrets
import logging
import uuid
import requests
import httpx
import bcrypt
import jwt
from pathlib import Path
from pydantic import BaseModel, Field, EmailStr, ConfigDict
from typing import List, Optional, Literal
from datetime import datetime, timezone, timedelta

from email_service import send_email, notify_admin
from storage_service import init_storage, put_object, get_object, build_upload_path
from certificate_service import generate_certificate, assets_ready as certificate_assets_ready

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / ".env")

# --- Supabase (Postgres via PostgREST) ---
supabase_url = os.environ["SUPABASE_URL"]
supabase_key = os.environ.get("SUPABASE_SECRET_KEY") or os.environ["SUPABASE_SERVICE_ROLE_KEY"]
client = PGClient(supabase_url, supabase_key)
db = client

# Session tokens are signed with this. It must never have a literal fallback:
# this file is public, so a known default would let anyone mint a valid admin
# token and skip the login screen entirely.
#
# With nothing set we generate a random secret for this process instead of
# failing to boot. The site keeps working; the cost is that everyone is signed
# out whenever the backend restarts, and the warning below says why.
JWT_SECRET = os.environ.get("JWT_SECRET")
_JWT_SECRET_WAS_GENERATED = not JWT_SECRET
if not JWT_SECRET:
    JWT_SECRET = secrets.token_urlsafe(48)
JWT_ALG = "HS256"
JWT_EXP_HOURS = 24 * 7

app = FastAPI(title="SCALE India API")
api_router = APIRouter(prefix="/api")

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

if _JWT_SECRET_WAS_GENERATED:
    logger.warning(
        "JWT_SECRET is not set, so a random one was generated for this process. "
        "Sessions will not survive a restart. Set JWT_SECRET in the environment."
    )

security = HTTPBearer(auto_error=False)


# ===================== Models =====================
def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class User(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    email: EmailStr
    name: str = ""
    role: str = "user"
    created_at: str = Field(default_factory=now_iso)


class UserCreate(BaseModel):
    email: EmailStr
    password: str
    name: Optional[str] = ""


class UserLogin(BaseModel):
    email: EmailStr
    password: str


class ExtraField(BaseModel):
    key: str
    label: str
    type: Literal[
        "text", "textarea", "email", "number",
        "yesno", "select", "checkbox", "radio", "file",
    ] = "text"
    required: bool = False
    options: List[str] = []  # for select / radio
    # In team-mode events, "team" = single answer for the team (captain fills),
    # "member" = each member answers individually. Ignored for individual-mode events.
    scope: Literal["team", "member"] = "team"
    help_text: str = ""


class EventItem(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    title: str
    description: str = ""
    about: str = ""  # long-form for detail page
    status: str = "live"  # live | coming_soon
    cta_label: str = "Event Details"
    date: str = ""
    location: str = ""
    price_inr: float = 500.0
    order: int = 0
    # Per-event form config
    registration_mode: Literal["individual", "team"] = "individual"
    team_size_min: int = 2
    team_size_max: int = 5
    eligibility: str = ""
    extra_fields: List[ExtraField] = []
    registration_open: bool = True
    registration_closed_message: str = "Registration is currently closed for this event. Check back soon."
    # Free/no-registration events (e.g. the case competition): hides the
    # scholarship CTA + the Register Now/payment form on the public page,
    # and lets materials.documents be fetched/downloaded with no
    # registration/payment gate at all.
    public_materials: bool = False
    hide_registration: bool = False
    prize_pool: str = ""  # optional prize breakdown, shown as a highlighted block
    disclaimer: str = ""  # optional legal/educational-use note, shown in very small print


class EventUpdate(BaseModel):
    """Partial update schema for PUT /events/{id}. All fields optional; enforces
    the same type constraints as EventItem when provided. Use .model_dump(exclude_unset=True)
    to persist only what the admin sent. Extra fields (like `id`, `created_at`) are
    silently ignored — the frontend often round-trips the full event object."""
    model_config = ConfigDict(extra="ignore")

    title: Optional[str] = None
    description: Optional[str] = None
    about: Optional[str] = None
    status: Optional[Literal["live", "coming_soon"]] = None
    cta_label: Optional[str] = None
    date: Optional[str] = None
    location: Optional[str] = None
    price_inr: Optional[float] = None
    order: Optional[int] = None
    registration_mode: Optional[Literal["individual", "team"]] = None
    team_size_min: Optional[int] = None
    team_size_max: Optional[int] = None
    eligibility: Optional[str] = None
    extra_fields: Optional[List[ExtraField]] = None
    registration_open: Optional[bool] = None
    registration_closed_message: Optional[str] = None
    public_materials: Optional[bool] = None
    hide_registration: Optional[bool] = None
    prize_pool: Optional[str] = None
    disclaimer: Optional[str] = None


def _serialize_event(doc: dict) -> dict:
    """Run a DB doc through EventItem to apply defaults to legacy rows."""
    if not doc:
        return doc
    return EventItem(**doc).model_dump()


class SessionItem(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    topic: str
    speaker: str
    date: str
    description: str = ""
    order: int = 0


class ContactForm(BaseModel):
    name: str
    school: Optional[str] = ""
    subject: str
    message: str
    email: EmailStr


class EventRegistrationForm(BaseModel):
    """Flexible registration payload; shape validated server-side per event config."""
    event_id: str
    # Individual mode fields (required when mode == individual)
    name: Optional[str] = None
    school: Optional[str] = None
    grade: Optional[str] = None
    email: Optional[EmailStr] = None
    phone: Optional[str] = None
    parent_name: Optional[str] = None
    parent_phone: Optional[str] = None
    parent_email: Optional[EmailStr] = None
    # Team mode fields (required when mode == team)
    team_name: Optional[str] = None
    members: Optional[List[dict]] = None  # [{name, school, grade, email, phone}]
    # Custom extra answers
    extras: Optional[dict] = None  # {key: value}


class ResearchApplicationForm(BaseModel):
    """An application to the SCALE Research Fellowship, from the form on
    /research. Deliberately a first-party form rather than an embed, so the
    responses land in this database and show up in the admin area."""
    name: str
    grade: str
    email: EmailStr
    school: str
    location: str
    track: str


class EventScholarshipForm(BaseModel):
    event_id: str
    name: str
    school: str
    grade: str
    email: EmailStr
    phone: str
    parent_name: str
    parent_email: EmailStr
    financial_proof: str  # text describing situation / link to doc
    why_participate: str
    proof_file_id: Optional[str] = None  # uploaded file reference (FileRef.id)


class ThemeConfig(BaseModel):
    crimson: str = "#B01020"
    dark_red: str = "#4A0008"
    white: str = "#FFFFFF"
    off_white: str = "#FAF8F5"
    black: str = "#0F0F0F"
    gold: str = "#C9931A"
    gold_light: str = "#F5C842"
    cream: str = "#F4ECD8"


class SiteContent(BaseModel):
    """All editable text blocks. Single document with id='main'."""
    id: str = "main"
    hero_label: str = "India's First National Student Organisation"
    hero_headline: str = "India's Home for the Next Generation of Business, Finance & Leadership Talent."
    hero_subtext: str = "SCALE gives India's high school students real-world business experience through competitions, expert sessions, and a national community of equally ambitious peers."
    hero_cta_primary: str = "Explore Events"
    hero_cta_secondary: str = "Our Team"
    fields_strip: List[str] = ["Business Strategy", "Finance & Investing", "Marketing", "Leadership"]
    pillars: List[dict] = [
        {"title": "PARTICIPATE", "desc": "Join national competitions that test your business, finance, and leadership instincts against India's sharpest high schoolers."},
        {"title": "LEARN", "desc": "Attend exclusive sessions with industry leaders, founders, investors, and analysts shaping the economy."},
        {"title": "LEAD", "desc": "Step up as a chapter head, competition captain, or national ambassador — lead peers and build real leadership experience."},
        {"title": "GROW", "desc": "Build a portfolio of competitions, credentials, and a peer network that compounds for years to come."},
    ]
    upcoming_event_title: str = "Mock Stock Market & Investment Challenge"
    upcoming_event_date: str = "Launching May 2025"
    upcoming_event_desc: str = "Test your investing instincts. Analyse real markets, build a portfolio, and defend your financial decisions to a panel of judges."
    about_paragraph: str = "SCALE — the Society of Commerce, Analytics, Leadership and Entrepreneurship — is India's first national student organisation built for high schoolers serious about business, finance, marketing, and leadership. We exist to give ambitious students the stage, the skills, and the network that India's current education system rarely provides at the high school level."
    why_scale_items: List[dict] = [
        {"title": "A credential, not a club", "desc": "SCALE participation is a verifiable marker of ambition, initiative, and real-world capability — the kind that strengthens college applications to the world's top universities."},
        {"title": "Real-world skills", "desc": "Stock market simulation, business strategy, case competitions, marketing teardowns — all designed around how business actually works, not textbook theory."},
        {"title": "India needs this", "desc": "India produces the most number of high schoolers on the planet. Until now, none have had a dedicated national platform for business, finance, and leadership. We are that platform."},
    ]
    competitions_teaser: str = "More competitions coming across business, finance, marketing, and leadership."
    contact_email: str = "scalesupportteam2@gmail.com"
    contact_instagram: str = "@scale.national"
    contact_linkedin: str = "SCALE India"
    contact_youtube: str = "@Scale-national"
    # Retired: the footer no longer shows a tagline. The field is kept so that
    # content rows saved earlier still validate; nothing reads it any more.
    footer_tagline: str = ""

    # Eyebrow labels + section headlines — all admin-editable
    pillars_eyebrow: str = "The SCALE Experience"
    pillars_headline: str = "Four pillars. One serious platform for India's ambitious high schoolers."
    whatis_eyebrow: str = "What is SCALE"
    whatis_headline: str = "India's first serious national platform for high school business talent."
    why_eyebrow: str = "Why SCALE"
    events_eyebrow: str = "Events & Sessions"
    events_headline: str = "Compete nationally. Learn from the best. Build a track record."
    contact_eyebrow: str = "Contact"
    contact_headline: str = "Reach out. We read every message."
    hero_ticker: str = "Credential · Competition · Community"

    # Event detail page chrome (shared across events)
    event_detail_about_label: str = "About this event"
    event_detail_eligibility_label: str = "Eligibility"
    event_detail_eligibility_body: str = "Open to students in grades 9–12. This is an individual competition — one student, one entry."
    event_detail_scholarship_label: str = "Need financial support?"
    event_detail_scholarship_body: str = "SCALE offers full scholarships for students who cannot afford the registration fee. Apply confidentially."

    # Community page (schools/NGOs) chrome — admin-editable
    community_eyebrow: str = "Community"
    community_headline: str = "Schools & NGOs we work with."
    community_about: str = "SCALE partners with schools and NGOs across India to bring business, finance, and leadership education directly to students who wouldn't otherwise have access to it. Explore the communities we work with below."

    # Our Team page chrome — admin-editable
    team_eyebrow: str = "Our Team"
    team_headline: str = "The people building SCALE."
    team_about: str = "A small, committed team of students driving SCALE's mission forward."

    # SCALE Courses page chrome — admin-editable
    courses_eyebrow: str = "SCALE Courses"
    courses_headline: str = "Free, high-quality courses for every student."
    courses_about: str = "SCALE offers high-quality, intellectually serious courses for free to all students — no fees, no catches. Sign up with your name and email, work through each lesson's video, materials, and quiz, and earn a certificate once you've passed every quiz in the course."

    # Apply page (Tally membership application) chrome — admin-editable
    apply_eyebrow: str = "Join SCALE"
    apply_headline: str = "Apply to be a SCALE member."
    apply_about: str = "SCALE is built and run by students. Apply below to lead a SCALE chapter in India or elsewhere in the world, or to join as a volunteer teaching our Community sessions. The form takes a few minutes and we read every application."

    # SCALE Research Fellowship page chrome — admin-editable. Wording follows
    # the fellowship carousel deck; the tracks, steps and mentor line live in
    # the page component itself.
    research_eyebrow: str = "SCALE Research"
    research_headline: str = "Your question, answered with evidence."
    research_about: str = "The SCALE Research Fellowship takes a student from a question to a finished research paper. Pick one of three tracks, learn how research is actually done, write your paper with a mentor whose own work is already published, and submit it to a journal with our help."
    research_cta_label: str = "Apply to the Fellowship"
    # Published papers. Each row: {title, author, track, journal, url}. `url`
    # may be empty while a paper is accepted but not yet online. Kept on the
    # content document (like `pillars`) rather than as its own collection:
    # the list is short, admin-edited and read by everyone.
    research_papers: List[dict] = [
        {
            "title": "Disrupting the Kirana: A Literature Review of Predatory Pricing in India\u2019s Quick Commerce Sector and the Limits of Competition Law",
            "author": "Veer Singh Sahni",
            "track": "B",
            "journal": "The Oxford Journal of Student Scholarship",
            "url": "https://www.oxfordjss.org/oct-2026-vol-12-issue-7/disrupting-the-kirana-a-literature-review-of-predatory-pricing-in-india\u2019s-quick-commerce-sector-and-the-limits-of-competition-law",
        },
        {
            "title": "How Much Does the Order Change Between Prejudging and Finals at the Mr. Olympia? Scorecard Evidence From the Men\u2019s Open, 2015\u20132025",
            "author": "Veer Singh Sahni",
            "track": "C",
            "journal": "Wharton Sports Analytics Journal",
            "url": "https://wsb.wharton.upenn.edu/how-much-does-the-order-change-between-prejudging-and-finals-at-the-mr-olympia-scorecard-evidence-from-the-mens-open-2015-2025/",
        },
    ]
    # Where the page's main button points. "#apply" scrolls to the Fellowship
    # application form further down the same page; a path or a full URL both
    # work too, if applications ever move somewhere else.
    research_cta_url: str = "#apply"

    # Page visibility toggles — admin can hide these fixed CMS pages from the
    # nav and from direct navigation without deleting their content.
    community_page_visible: bool = True
    team_page_visible: bool = False
    courses_page_visible: bool = True
    apply_page_visible: bool = True
    research_page_visible: bool = True


class FormSubmissionRecord(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    type: str
    data: dict
    created_at: str = Field(default_factory=now_iso)


# ===================== Custom Pages (admin-managed) =====================
class PageBlock(BaseModel):
    """A single content block on a custom page. `props` is a flexible dict
    interpreted by the frontend renderer based on `type`."""
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    type: Literal["hero", "section", "cards", "cta", "image", "richtext"] = "section"
    props: dict = Field(default_factory=dict)


class Page(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    slug: str  # URL slug, e.g. "scale-plus"
    title: str
    nav_label: str = ""
    show_in_nav: bool = True
    published: bool = True
    order: int = 0
    blocks: List[PageBlock] = []
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


class PageUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    slug: Optional[str] = None
    title: Optional[str] = None
    nav_label: Optional[str] = None
    show_in_nav: Optional[bool] = None
    published: Optional[bool] = None
    order: Optional[int] = None
    blocks: Optional[List[PageBlock]] = None


class GalleryImage(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    url: str
    caption: str = ""


class CommunityGroup(BaseModel):
    """A school/NGO 'tab' on the Community page. Only admins can create, edit,
    or delete these — public visitors just browse and expand them."""
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str
    type: Literal["school", "ngo"] = "school"
    image_url: str = ""
    attendance_count: int = 0
    subject: str = ""
    mentor_name: str = ""
    order: int = 0
    # Detail-view extras — each independently removable by the admin.
    show_para: bool = True
    para: str = ""
    show_impact: bool = True
    impact_percentage: int = 0
    gallery: List[GalleryImage] = []
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


class CommunityGroupUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: Optional[str] = None
    type: Optional[Literal["school", "ngo"]] = None
    image_url: Optional[str] = None
    attendance_count: Optional[int] = None
    subject: Optional[str] = None
    mentor_name: Optional[str] = None
    order: Optional[int] = None
    show_para: Optional[bool] = None
    para: Optional[str] = None
    show_impact: Optional[bool] = None
    impact_percentage: Optional[int] = None
    gallery: Optional[List[GalleryImage]] = None


class TeamMember(BaseModel):
    """A member 'tab' on the Our Team page. Admin-managed only."""
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str
    designation: str = ""
    image_url: str = ""
    bio: str = ""
    order: int = 0
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


class TeamMemberUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: Optional[str] = None
    designation: Optional[str] = None
    image_url: Optional[str] = None
    bio: Optional[str] = None
    order: Optional[int] = None


class QuizOption(BaseModel):
    text: str


class QuizQuestion(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    question: str
    options: List[str] = []
    correct_index: int = 0
    explanation: Optional[str] = None


class Lesson(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    course_id: str
    order: int = 1
    title: str
    youtube_url: Optional[str] = None
    summary_pdf_id: Optional[str] = None
    ppt_pdf_id: Optional[str] = None
    quiz: List[QuizQuestion] = []
    passing_pct: int = 60
    created_at: str = Field(default_factory=now_iso)


class LessonUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    order: Optional[int] = None
    title: Optional[str] = None
    youtube_url: Optional[str] = None
    summary_pdf_id: Optional[str] = None
    ppt_pdf_id: Optional[str] = None
    quiz: Optional[List[QuizQuestion]] = None
    passing_pct: Optional[int] = None


class Course(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    slug: str
    title: str
    subtitle: Optional[str] = None
    description: Optional[str] = None
    published: bool = True
    order: int = 1
    # Learners the course had before enrolments were being counted. The number
    # shown on the site is this plus the live enrolment count, so the figure
    # never drops when the counting method changes. Editable via
    # PUT /admin/courses/{id}.
    enrolled_base: int = 0
    created_at: str = Field(default_factory=now_iso)


class CourseUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    slug: Optional[str] = None
    title: Optional[str] = None
    subtitle: Optional[str] = None
    description: Optional[str] = None
    published: Optional[bool] = None
    order: Optional[int] = None
    enrolled_base: Optional[int] = None


class Learner(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str
    email: str
    created_at: str = Field(default_factory=now_iso)


class LearnerSignup(BaseModel):
    name: str
    email: EmailStr


class QuizSubmitIn(BaseModel):
    learner_id: str = ""  # unused; learner identity comes from the bearer token
    answers: List[int] = []  # answers[i] = selected option index for quiz[i]


class PaymentTransaction(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    session_id: str
    registration_id: Optional[str] = None
    event_id: Optional[str] = None
    amount: float
    currency: str = "inr"
    payment_status: str = "initiated"
    metadata: dict = {}
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


# ===================== Auth helpers =====================
def _resolve_public_origin(request: Request) -> str:
    """Return the public FRONTEND base URL (no trailing slash) for links that
    must open the React app in a browser (payment page, scholarship form,
    Cashfree return_url, etc). We prefer the explicit PUBLIC_BASE_URL env var
    (set in deployment to the frontend's real domain) over Origin/Referer
    headers, since those are only present on browser-originated requests and
    this is also called from server-to-server flows."""
    env_url = (os.environ.get("PUBLIC_BASE_URL") or "").strip()
    if env_url:
        return env_url.rstrip("/")
    origin = (request.headers.get("origin") or "").strip()
    if origin:
        return origin.rstrip("/")
    referer = (request.headers.get("referer") or "").strip()
    if referer:
        from urllib.parse import urlsplit
        parts = urlsplit(referer)
        if parts.scheme and parts.netloc:
            return f"{parts.scheme}://{parts.netloc}"
    return str(request.base_url).rstrip("/")


def _resolve_backend_origin(request: Request) -> str:
    """Return the public BACKEND base URL (no trailing slash) for links that
    must hit this API directly rather than the frontend app — currently only
    the Cashfree webhook notify_url. Prefers an explicit BACKEND_PUBLIC_URL
    env var; falls back to request.base_url, which on a normal reverse-proxy
    deployment (Render, etc.) already reflects the real public hostname via
    the forwarded Host header."""
    env_url = (os.environ.get("BACKEND_PUBLIC_URL") or "").strip()
    if env_url:
        return env_url.rstrip("/")
    return str(request.base_url).rstrip("/")


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()


def verify_password(pw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode(), hashed.encode())
    except Exception:
        return False


def create_token(user_id: str, role: str) -> str:
    payload = {
        "sub": user_id,
        "role": role,
        "exp": datetime.now(timezone.utc) + timedelta(hours=JWT_EXP_HOURS),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALG)


async def get_current_user(creds: HTTPAuthorizationCredentials = Depends(security)) -> dict:
    if not creds:
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        payload = jwt.decode(creds.credentials, JWT_SECRET, algorithms=[JWT_ALG])
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid token")
    user = await db.users.find_one({"id": payload["sub"]}, {"_id": 0, "password": 0})
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    return user


async def require_admin(user: dict = Depends(get_current_user)) -> dict:
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    return user


async def get_current_learner(creds: HTTPAuthorizationCredentials = Depends(security)) -> dict:
    """Separate, lightweight learner-auth path (role 'learner') for the
    Courses/LMS feature — deliberately kept apart from admin/user auth
    (get_current_user looks up db.users; this looks up db.learners) so a
    learner's email+name signup never collides with an admin session even
    if both tokens happen to be present in the browser at once."""
    if not creds:
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        payload = jwt.decode(creds.credentials, JWT_SECRET, algorithms=[JWT_ALG])
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid token")
    if payload.get("role") != "learner":
        raise HTTPException(status_code=401, detail="Not a learner token")
    learner = await db.learners.find_one({"id": payload["sub"]}, {"_id": 0})
    if not learner:
        raise HTTPException(status_code=401, detail="Learner not found")
    return learner


# ===================== Seed + init =====================
@app.on_event("startup")
async def startup():
    # Initialise object storage (non-blocking — log failure but continue)
    try:
        init_storage()
    except Exception as e:
        logger.warning(f"Object storage unavailable: {e}")

    # The admin password comes from the environment and nowhere else.
    #
    # There used to be a literal fallback password here. This file is tracked in
    # a public repository, so that string was readable by anyone, and because
    # the block below rewrites the password on every startup, that public string
    # WAS the live admin password whenever ADMIN_PASSWORD was unset - and
    # changing it in the admin UI would be undone by the next restart.
    #
    # With no ADMIN_PASSWORD set we now skip this block entirely rather than
    # fall back to anything. The site keeps serving; the admin account is just
    # left alone.
    admin_email = os.environ.get("ADMIN_EMAIL", "scalesupportteam2@gmail.com")
    admin_pw = os.environ.get("ADMIN_PASSWORD")
    if not admin_pw:
        logger.warning(
            "ADMIN_PASSWORD is not set, so the admin account was not seeded or "
            "reset. Set it in the environment to create or update the admin login."
        )
    else:
        existing = await db.users.find_one({"email": admin_email}, {"_id": 0})
        if not existing:
            admin = User(email=admin_email, name="SCALE Admin", role="admin")
            doc = admin.model_dump()
            doc["password"] = hash_password(admin_pw)
            await db.users.insert_one(doc)
            logger.info(f"Seeded admin user: {admin_email}")
        else:
            await db.users.update_one(
                {"email": admin_email},
                {"$set": {"role": "admin", "password": hash_password(admin_pw)}},
            )

    existing_content = await db.content.find_one({"id": "main"}, {"_id": 0})
    if not existing_content:
        await db.content.insert_one(SiteContent().model_dump())
        logger.info("Seeded default site content")
    else:
        # Remove SCALE+ keys if leftover from previous schema
        await db.content.update_one(
            {"id": "main"},
            {"$unset": {
                "scale_plus_intro": "",
                "scale_plus_sessions": "",
                "scale_plus_newsletter": "",
                "pricing_monthly": "",
                "pricing_yearly": "",
                "scholarship_callout": "",
                "scholarship_body": "",
                "situational_title": "",
                "situational_desc": "",
                "founder_name": "",
                "founder_title": "",
                "founder_story": "",
                "vision_quote": "",
                "story_eyebrow": "",
                "story_headline": "",
                "vision_eyebrow": "",
            }},
        )

    existing_theme = await db.theme.find_one({"id": "main"}, {"_id": 0})
    if not existing_theme:
        doc = ThemeConfig().model_dump()
        doc["id"] = "main"
        await db.theme.insert_one(doc)

    # Seed flags live in a dedicated app_meta doc, NOT a "count == 0" check.
    # Reason: count==0 re-fires the seed on every container restart once an
    # admin deletes every row in a collection (confirmed bug — Render
    # free-tier containers restart often: redeploys, cold-starts after idle
    # spindown), silently resurrecting "deleted" events/sessions/team
    # members. A one-time flag means a genuinely-emptied collection stays
    # empty. The count==0 checks below are kept ONLY as a belt-and-braces
    # guard against double-inserting defaults on the first deploy after this
    # change, when the flag doc doesn't exist yet but the tables already
    # have real (possibly admin-edited) data in them.
    seed_flags = await db.app_meta.find_one({"id": "seed_flags"}, {"_id": 0}) or {}
    new_flags = {}

    if not seed_flags.get("events_seeded"):
        if await db.events.count_documents({}) == 0:
            e1 = EventItem(
                title="Mock Stock Market & Investment Challenge",
                description="Test your investing instincts. Analyse real markets, build a portfolio, and defend your financial decisions to a panel of judges.",
                about="The Mock Stock Market & Investment Challenge is SCALE's flagship live competition. Teams of 1–3 students receive a virtual portfolio of ₹10,00,000 and trade real-time market data over a 4-week window. Performance is evaluated not just on returns, but also on the rigour of investment thesis, risk management, and sector calls. The top 12 teams pitch their strategies live to a panel of analysts and CFAs in the national finals. Open to all students from grades 9–12 across India.",
                status="live",
                cta_label="Event Details",
                date="May 2025",
                location="Online + Mumbai Finals",
                price_inr=500.0,
                order=1,
            )
            e2 = EventItem(
                title="Situational Business Challenge",
                description="Teams placed in high-pressure real-world business scenarios. Think fast, strategise sharp, present with conviction.",
                about="The Situational Business Challenge drops teams into real-world Indian business scenarios — pricing crisis, distribution failure, brand controversy — with 90 minutes to build a recovery strategy and present it to a jury of MBAs and operators. Tests strategic thinking, time management, and on-the-spot communication.",
                status="coming_soon",
                cta_label="Event Details",
                date="Coming Soon",
                location="TBA",
                price_inr=500.0,
                order=2,
            )
            await db.events.insert_many([e1.model_dump(), e2.model_dump()])
        new_flags["events_seeded"] = True

    if not seed_flags.get("sessions_seeded"):
        if await db.sessions_list.count_documents({}) == 0:
            s1 = SessionItem(topic="Reading Financial Statements Like a CFA", speaker="Industry Analyst — TBA", date="TBA", order=1)
            s2 = SessionItem(topic="How Founders Actually Build Brands", speaker="Founder Speaker — TBA", date="TBA", order=2)
            await db.sessions_list.insert_many([s1.model_dump(), s2.model_dump()])
        new_flags["sessions_seeded"] = True

    if not seed_flags.get("team_seeded"):
        if await db.team_members.count_documents({}) == 0:
            team_seed = [
                TeamMember(name="Veer Singh Sahni", designation="Founder", order=1),
                TeamMember(name="Abhir Mehani", designation="Team Member", order=2),
                TeamMember(name="Ardas Mahajan", designation="Team Member", order=3),
                TeamMember(name="Daksh Vohra", designation="Team Member", order=4),
            ]
            await db.team_members.insert_many([m.model_dump() for m in team_seed])
        new_flags["team_seeded"] = True

    # The enrolment figure shown on a course is `enrolled_base` + live
    # enrolments. The two existing courses were running long before anything
    # was counted, so they keep the totals they were launched with; every
    # learner who starts one from now on is added on top. Keyed by course
    # order, which is what "Course 1" / "Course 2" mean on the site.
    #
    # One-time, and only applied to a course that has no base yet, so an
    # admin can change the number afterwards (PUT /admin/courses/{id}) without
    # a restart putting it back. The flag is not set while there are no
    # courses at all: on a fresh database the course rows are created later by
    # seed_course1.py, and this has to still be waiting for them.
    if not seed_flags.get("course_enrolled_base_set"):
        starting_enrolment = {1: 72, 2: 57}
        existing_courses = await db.courses.find({}, {"_id": 0}).to_list(200)
        for c in existing_courses:
            if c.get("enrolled_base") is not None:
                continue
            try:
                order = int(c.get("order") or 0)
            except (TypeError, ValueError):
                order = 0
            await db.courses.update_one(
                {"id": c["id"]}, {"$set": {"enrolled_base": starting_enrolment.get(order, 0)}}
            )
        if existing_courses:
            new_flags["course_enrolled_base_set"] = True

    # Note: Course 1 ("Personal Finance & Money Decisions") and its lessons
    # are NOT auto-seeded here like events/sessions/team above. Unlike those,
    # each lesson needs real uploaded PDF file_refs (summary/ppt) created via
    # the storage layer first — that's a one-time data-population step done
    # via backend/scripts/seed_course1.py (run once against the real DB),
    # not something safe to recreate blindly on every cold start.

    if new_flags:
        await db.app_meta.update_one({"id": "seed_flags"}, {"$set": new_flags}, upsert=True)


@app.on_event("shutdown")
async def shutdown():
    await client.close()


# ===================== Auth routes =====================
@api_router.post("/auth/signup")
async def signup(body: UserCreate):
    existing = await db.users.find_one({"email": body.email}, {"_id": 0})
    if existing:
        raise HTTPException(status_code=400, detail="Email already registered")
    user = User(email=body.email, name=body.name or "", role="user")
    doc = user.model_dump()
    doc["password"] = hash_password(body.password)
    await db.users.insert_one(doc)
    token = create_token(user.id, user.role)
    return {"token": token, "user": user.model_dump()}


@api_router.post("/auth/login")
async def login(body: UserLogin):
    user = await db.users.find_one({"email": body.email}, {"_id": 0})
    if not user or not verify_password(body.password, user.get("password", "")):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    token = create_token(user["id"], user["role"])
    user.pop("password", None)
    return {"token": token, "user": user}


@api_router.get("/auth/me")
async def me(user: dict = Depends(get_current_user)):
    return user


# ===================== Content (CMS) =====================
@api_router.get("/content")
async def get_content():
    doc = await db.content.find_one({"id": "main"}, {"_id": 0})
    # Run through the model so fields added after this doc was first saved
    # (e.g. new page-visibility toggles) backfill their declared defaults
    # instead of silently coming back as None.
    return SiteContent(**(doc or {})).model_dump()


@api_router.put("/content")
async def update_content(body: dict, _admin: dict = Depends(require_admin)):
    body["id"] = "main"
    await db.content.update_one({"id": "main"}, {"$set": body}, upsert=True)
    doc = await db.content.find_one({"id": "main"}, {"_id": 0})
    return SiteContent(**(doc or {})).model_dump()


# ===================== Theme =====================
@api_router.get("/theme")
async def get_theme():
    doc = await db.theme.find_one({"id": "main"}, {"_id": 0})
    if not doc:
        doc = ThemeConfig().model_dump()
        doc["id"] = "main"
    return doc


@api_router.put("/theme")
async def update_theme(body: dict, _admin: dict = Depends(require_admin)):
    body["id"] = "main"
    await db.theme.update_one({"id": "main"}, {"$set": body}, upsert=True)
    doc = await db.theme.find_one({"id": "main"}, {"_id": 0})
    return doc


# ===================== Events =====================
@api_router.get("/events")
async def list_events():
    items = await db.events.find({}, {"_id": 0}).sort("order", 1).to_list(200)
    return [_serialize_event(it) for it in items]


@api_router.get("/events/{event_id}")
async def get_event(event_id: str):
    doc = await db.events.find_one({"id": event_id}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Event not found")
    return _serialize_event(doc)


@api_router.post("/events")
async def create_event(body: EventItem, _admin: dict = Depends(require_admin)):
    doc = body.model_dump()
    await db.events.insert_one(doc)
    doc.pop("_id", None)
    return _serialize_event(doc)


@api_router.put("/events/{event_id}")
async def update_event(event_id: str, body: EventUpdate, _admin: dict = Depends(require_admin)):
    patch = body.model_dump(exclude_unset=True)
    # Cross-field invariant that Pydantic alone can't express
    tmin = patch.get("team_size_min")
    tmax = patch.get("team_size_max")
    if tmin is not None and tmax is not None and tmin > tmax:
        raise HTTPException(status_code=400, detail="team_size_min cannot exceed team_size_max")
    if not patch:
        doc = await db.events.find_one({"id": event_id}, {"_id": 0})
        if not doc:
            raise HTTPException(status_code=404, detail="Event not found")
        return _serialize_event(doc)

    await db.events.update_one({"id": event_id}, {"$set": patch})
    doc = await db.events.find_one({"id": event_id}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Event not found")
    return _serialize_event(doc)


@api_router.delete("/events/{event_id}")
async def delete_event(event_id: str, _admin: dict = Depends(require_admin)):
    await db.events.delete_one({"id": event_id})
    return {"ok": True}


# ===================== Custom Pages CMS =====================
def _serialize_page(doc: dict) -> dict:
    if not doc:
        return doc
    return Page(**doc).model_dump()


@api_router.get("/pages")
async def list_pages():
    items = await db.pages.find({"published": True}, {"_id": 0}).sort("order", 1).to_list(200)
    return [_serialize_page(it) for it in items]


@api_router.get("/admin/pages")
async def admin_list_pages(_admin: dict = Depends(require_admin)):
    items = await db.pages.find({}, {"_id": 0}).sort("order", 1).to_list(200)
    return [_serialize_page(it) for it in items]


@api_router.get("/pages/{slug}")
async def get_page(slug: str):
    doc = await db.pages.find_one({"slug": slug, "published": True}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Page not found")
    return _serialize_page(doc)


@api_router.get("/admin/pages/{page_id}")
async def admin_get_page(page_id: str, _admin: dict = Depends(require_admin)):
    """Admin can fetch any page (incl. drafts) by id."""
    doc = await db.pages.find_one({"id": page_id}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Page not found")
    return _serialize_page(doc)


SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


def _normalize_slug(raw: str) -> str:
    s = (raw or "").strip().lower().replace(" ", "-")
    if not SLUG_RE.match(s):
        raise HTTPException(status_code=400, detail="Slug must be lowercase letters, digits, and hyphens (max 64 chars, must start with a letter or digit).")
    return s


@api_router.post("/pages")
async def create_page(body: Page, _admin: dict = Depends(require_admin)):
    slug = _normalize_slug(body.slug)
    existing = await db.pages.find_one({"slug": slug}, {"_id": 0})
    if existing:
        raise HTTPException(status_code=400, detail=f"Page with slug '{slug}' already exists")
    data = body.model_dump()
    data["slug"] = slug
    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    await db.pages.insert_one(data)
    data.pop("_id", None)
    return _serialize_page(data)


@api_router.put("/pages/{page_id}")
async def update_page(page_id: str, body: PageUpdate, _admin: dict = Depends(require_admin)):
    existing = await db.pages.find_one({"id": page_id}, {"_id": 0})
    if not existing:
        raise HTTPException(status_code=404, detail="Page not found")
    patch = body.model_dump(exclude_unset=True)
    if "slug" in patch:
        patch["slug"] = _normalize_slug(patch["slug"])
        clash = await db.pages.find_one({"slug": patch["slug"], "id": {"$ne": page_id}}, {"_id": 0})
        if clash:
            raise HTTPException(status_code=400, detail=f"Slug '{patch['slug']}' already in use")
    patch["updated_at"] = now_iso()
    await db.pages.update_one({"id": page_id}, {"$set": patch})
    doc = await db.pages.find_one({"id": page_id}, {"_id": 0})
    return _serialize_page(doc)


@api_router.delete("/pages/{page_id}")
async def delete_page(page_id: str, _admin: dict = Depends(require_admin)):
    await db.pages.delete_one({"id": page_id})
    return {"ok": True}


# ===================== Community (schools/NGOs) =====================
def _serialize_community(doc: dict) -> dict:
    if not doc:
        return doc
    return CommunityGroup(**doc).model_dump()


@api_router.get("/community")
async def list_community():
    items = await db.community.find({}, {"_id": 0}).sort("order", 1).to_list(500)
    return [_serialize_community(it) for it in items]


@api_router.post("/community")
async def create_community_group(body: CommunityGroup, _admin: dict = Depends(require_admin)):
    doc = body.model_dump()
    await db.community.insert_one(doc)
    doc.pop("_id", None)
    return _serialize_community(doc)


@api_router.put("/community/{group_id}")
async def update_community_group(group_id: str, body: CommunityGroupUpdate, _admin: dict = Depends(require_admin)):
    existing = await db.community.find_one({"id": group_id}, {"_id": 0})
    if not existing:
        raise HTTPException(status_code=404, detail="Community group not found")
    patch = body.model_dump(exclude_unset=True)
    if "gallery" in patch and patch["gallery"] is not None:
        patch["gallery"] = [GalleryImage(**g).model_dump() if not isinstance(g, dict) else g for g in patch["gallery"]]
    patch["updated_at"] = now_iso()
    await db.community.update_one({"id": group_id}, {"$set": patch})
    doc = await db.community.find_one({"id": group_id}, {"_id": 0})
    return _serialize_community(doc)


@api_router.delete("/community/{group_id}")
async def delete_community_group(group_id: str, _admin: dict = Depends(require_admin)):
    await db.community.delete_one({"id": group_id})
    return {"ok": True}


# ===================== Our Team =====================
def _serialize_team_member(doc: dict) -> dict:
    if not doc:
        return doc
    return TeamMember(**doc).model_dump()


@api_router.get("/team")
async def list_team():
    items = await db.team_members.find({}, {"_id": 0}).sort("order", 1).to_list(500)
    return [_serialize_team_member(it) for it in items]


@api_router.post("/team")
async def create_team_member(body: TeamMember, _admin: dict = Depends(require_admin)):
    doc = body.model_dump()
    await db.team_members.insert_one(doc)
    doc.pop("_id", None)
    return _serialize_team_member(doc)


@api_router.put("/team/{member_id}")
async def update_team_member(member_id: str, body: TeamMemberUpdate, _admin: dict = Depends(require_admin)):
    existing = await db.team_members.find_one({"id": member_id}, {"_id": 0})
    if not existing:
        raise HTTPException(status_code=404, detail="Team member not found")
    patch = body.model_dump(exclude_unset=True)
    patch["updated_at"] = now_iso()
    await db.team_members.update_one({"id": member_id}, {"$set": patch})
    doc = await db.team_members.find_one({"id": member_id}, {"_id": 0})
    return _serialize_team_member(doc)


@api_router.delete("/team/{member_id}")
async def delete_team_member(member_id: str, _admin: dict = Depends(require_admin)):
    await db.team_members.delete_one({"id": member_id})
    return {"ok": True}


# ===================== Sessions =====================
@api_router.get("/sessions")
async def list_sessions():
    items = await db.sessions_list.find({}, {"_id": 0}).sort("order", 1).to_list(200)
    return items


@api_router.post("/sessions")
async def create_session(body: SessionItem, _admin: dict = Depends(require_admin)):
    doc = body.model_dump()
    await db.sessions_list.insert_one(doc)
    doc.pop("_id", None)
    return doc


@api_router.put("/sessions/{sid}")
async def update_session(sid: str, body: dict, _admin: dict = Depends(require_admin)):
    body.pop("_id", None)
    await db.sessions_list.update_one({"id": sid}, {"$set": body})
    doc = await db.sessions_list.find_one({"id": sid}, {"_id": 0})
    return doc


@api_router.delete("/sessions/{sid}")
async def delete_session(sid: str, _admin: dict = Depends(require_admin)):
    await db.sessions_list.delete_one({"id": sid})
    return {"ok": True}


# ===================== Forms =====================
async def save_submission(submission_type: str, data: dict) -> str:
    rec = FormSubmissionRecord(type=submission_type, data=data)
    await db.submissions.insert_one(rec.model_dump())
    return rec.id


def _email_html_table(title: str, rows: list[tuple[str, str]], intro: str = "", cta_html: str = "") -> str:
    body = "".join(
        f"<tr><td style='padding:8px 12px;border:1px solid #eee;font-weight:600;width:35%'>{k}</td>"
        f"<td style='padding:8px 12px;border:1px solid #eee'>{v}</td></tr>"
        for k, v in rows
    )
    intro_html = f"<p style='font-size:15px;line-height:1.6;color:#333'>{intro}</p>" if intro else ""
    return f"""
    <div style="font-family: 'Helvetica Neue', Arial, sans-serif; max-width:640px; margin:0 auto; background:#FAF8F5; padding:24px;">
      <div style="background:#4A0008;color:#fff;padding:18px 24px;">
        <div style="font-size:11px;letter-spacing:0.3em;color:#F5C842;text-transform:uppercase;font-weight:700">SCALE India</div>
        <h2 style="margin:6px 0 0;font-family:Georgia,serif">{title}</h2>
      </div>
      <div style="background:#fff;padding:24px;border:1px solid #eee;border-top:none">
        {intro_html}
        <table style="border-collapse:collapse;width:100%;margin-top:12px;font-size:14px">{body}</table>
        {cta_html}
        <p style="color:#666;font-size:12px;margin-top:20px">— SCALE Support Team</p>
      </div>
    </div>
    """


@api_router.post("/forms/contact")
async def submit_contact(body: ContactForm):
    sid = await save_submission("contact", body.model_dump())
    html = _email_html_table("New Contact Form Submission", [
        ("Name", body.name),
        ("School/Organisation", body.school or "-"),
        ("Subject", body.subject),
        ("Contact Email", body.email),
        ("Message", body.message),
    ])
    notify_admin(f"SCALE Contact — {body.subject}", html, reply_to=body.email)
    return {"ok": True, "id": sid}


@api_router.post("/forms/research-fellowship")
async def submit_research_application(body: ResearchApplicationForm):
    """Public endpoint behind the Research Fellowship form. Stored as an
    ordinary submission (type "research_fellowship"), so it appears in the
    admin area's submissions list and its Fellowship tab with no extra
    plumbing, and the admin is emailed the same way as for a contact form."""
    sid = await save_submission("research_fellowship", body.model_dump())
    html = _email_html_table("New Research Fellowship Application", [
        ("Name", body.name),
        ("Grade", body.grade),
        ("Email", body.email),
        ("School", body.school),
        ("Location", body.location),
        ("Track", body.track),
    ])
    notify_admin(f"SCALE Research Fellowship — {body.name}", html, reply_to=body.email)
    return {"ok": True, "id": sid}


# ===================== Registration helpers =====================
def validate_mode_payload(body: "EventRegistrationForm", event: dict) -> list[str]:
    """Return a list of missing/invalid field paths for this registration body
    against the event's configured registration_mode + extra_fields. Raises
    HTTPException for unrecoverable mode/team-size violations."""
    mode = event.get("registration_mode", "individual")
    missing: list[str] = []

    if mode == "individual":
        for f in ["name", "school", "grade", "email", "phone", "parent_name", "parent_phone", "parent_email"]:
            if not getattr(body, f, None):
                missing.append(f)
    elif mode == "team":
        if not body.team_name:
            missing.append("team_name")
        if not body.members or not isinstance(body.members, list):
            missing.append("members")
        else:
            tmin = int(event.get("team_size_min", 2))
            tmax = int(event.get("team_size_max", 5))
            if not (tmin <= len(body.members) <= tmax):
                raise HTTPException(status_code=400, detail=f"Team must have between {tmin} and {tmax} members")
            for i, m in enumerate(body.members):
                for k in ["name", "school", "grade", "email", "phone"]:
                    if not m.get(k):
                        missing.append(f"members[{i}].{k}")
        for f in ["parent_name", "parent_phone", "parent_email"]:
            if not getattr(body, f, None):
                missing.append(f)
    else:
        raise HTTPException(status_code=400, detail=f"Unknown registration_mode '{mode}'")

    # Required extra_fields. Per-member-scoped extras live inside each member's `extras` dict.
    extras = body.extras or {}
    for ef in event.get("extra_fields", []):
        scope = ef.get("scope", "team")
        if not ef.get("required"):
            continue
        if mode == "team" and scope == "member":
            for i, m in enumerate(body.members or []):
                m_extras = (m.get("extras") or {}) if isinstance(m, dict) else {}
                if not m_extras.get(ef.get("key")):
                    missing.append(f"members[{i}].extras.{ef.get('key')}")
        else:
            if not extras.get(ef.get("key")):
                missing.append(f"extras.{ef.get('key')}")

    return missing


def build_email_rows(body: "EventRegistrationForm", event: dict, reg_id: str, mode: str) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Build the (student/parent rows, admin rows) for confirmation emails."""
    base_rows: list[tuple[str, str]] = [
        ("Event", event["title"]),
        ("Date", event.get("date", "-")),
        ("Mode", "Team" if mode == "team" else "Individual"),
        ("Registration ID", reg_id),
        ("Amount", f"₹{int(event.get('price_inr', 500))}"),
    ]
    if mode == "team":
        members_html = "<br>".join(
            f"{i+1}. {m.get('name','')} — {m.get('grade','')} — {m.get('school','')} ({m.get('email','')}, {m.get('phone','')})"
            for i, m in enumerate(body.members or [])
        )
        base_rows = [("Team", body.team_name)] + base_rows + [("Members", members_html)]
    else:
        base_rows = [("Student", body.name), ("School", body.school), ("Grade", body.grade)] + base_rows

    admin_rows: list[tuple[str, str]] = list(base_rows) + [
        ("Primary Contact", f"{body.parent_name} · {body.parent_phone} · {body.parent_email}"),
    ]
    extras = body.extras or {}
    for ef in event.get("extra_fields", []):
        scope = ef.get("scope", "team")
        label = ef.get("label") or ef.get("key")
        if mode == "team" and scope == "member":
            answers = []
            for i, m in enumerate(body.members or []):
                m_extras = (m.get("extras") or {}) if isinstance(m, dict) else {}
                ans = m_extras.get(ef.get("key"))
                if ans not in (None, ""):
                    answers.append(f"{m.get('name', f'Member {i+1}')}: {ans}")
            admin_rows.append((label, "<br>".join(answers) if answers else "-"))
        else:
            admin_rows.append((label, str(extras.get(ef.get("key"), "-"))))
    return base_rows, admin_rows


@api_router.post("/registrations")
async def register_for_event(body: EventRegistrationForm, request: Request):
    """Register student/team for an event based on event.registration_mode."""
    event = await db.events.find_one({"id": body.event_id}, {"_id": 0})
    if not event:
        raise HTTPException(status_code=404, detail="Event not found")
    if event.get("registration_open") is False:
        raise HTTPException(status_code=403, detail="Registration is closed for this event")

    mode = event.get("registration_mode", "individual")
    missing = validate_mode_payload(body, event)
    if missing:
        raise HTTPException(status_code=400, detail=f"Missing required fields: {', '.join(missing)}")

    # --- Compute display + contact values ---
    if mode == "team":
        display_name = body.team_name
        primary_email = body.members[0].get("email")
        primary_name = body.members[0].get("name")
    else:
        display_name = body.name
        primary_email = body.email
        primary_name = body.name

    reg_id = str(uuid.uuid4())
    rec = {
        "id": reg_id,
        "event_id": body.event_id,
        "event_title": event["title"],
        "mode": mode,
        "name": display_name,
        "school": body.school if mode == "individual" else (body.members[0].get("school") if body.members else ""),
        "grade": body.grade if mode == "individual" else (body.members[0].get("grade") if body.members else ""),
        "email": primary_email,
        "phone": body.phone if mode == "individual" else (body.members[0].get("phone") if body.members else ""),
        "parent_name": body.parent_name,
        "parent_phone": body.parent_phone,
        "parent_email": body.parent_email,
        "team_name": body.team_name,
        "members": body.members or [],
        "extras": body.extras or {},
        "amount_inr": event.get("price_inr", 500.0),
        "payment_status": "pending",
        "created_at": now_iso(),
    }
    await db.registrations.insert_one(rec)
    rec.pop("_id", None)
    await save_submission("registration", rec)

    # --- Email ---
    # Derive public-facing origin. The internal pod base_url
    # (`*.cluster-XX.preview.emergentcf.cloud`) is NOT publicly resolvable, so
    # emails must point at the user-facing host. Priority:
    #   1) PUBLIC_BASE_URL env var (set in deployment), 2) Origin header from
    #   the browser, 3) Referer header host, 4) fallback to request.base_url.
    origin = _resolve_public_origin(request)
    pay_link = f"{origin}/payment/{reg_id}"
    schol_link = f"{origin}/events/{event['id']}/scholarship?reg={reg_id}"
    cta_html = f"""
    <div style="margin-top:24px">
      <a href="{pay_link}" style="background:#B01020;color:#fff;text-decoration:none;padding:12px 24px;font-weight:600;display:inline-block;margin-right:8px">Complete Payment (₹{int(event.get('price_inr',500))})</a>
      <a href="{schol_link}" style="background:#fff;color:#B01020;text-decoration:none;padding:11px 23px;font-weight:600;display:inline-block;border:1.5px solid #B01020">Apply for Scholarship</a>
    </div>
    <p style="color:#666;font-size:12px;margin-top:12px">UPI and Credit Card accepted. Scholarships available — financial circumstances should never be a barrier.</p>
    """
    base_rows, admin_rows = build_email_rows(body, event, reg_id, mode)

    team_suffix = " (and your team's)" if mode == "team" else ""
    html_student = _email_html_table(
        "Registration Received",
        base_rows,
        intro=f"Hi {primary_name}, we've received your registration for <strong>{event['title']}</strong>. To confirm your spot{team_suffix}, please complete the payment below. If financial support is needed, a scholarship application is available.",
        cta_html=cta_html,
    )
    parent_intro_subject = "your child" if mode == "individual" else f"the team led by {primary_name}"
    html_parent = _email_html_table(
        "Your Child's SCALE Registration",
        base_rows,
        intro=f"Hello {body.parent_name}, {parent_intro_subject} has registered for SCALE's <strong>{event['title']}</strong>. To confirm the registration, please complete the payment using the button below.",
        cta_html=cta_html,
    )
    if mode == "team":
        for m in body.members or []:
            if m.get("email"):
                send_email(m["email"], m.get("name", "Participant"),
                           f"SCALE — Team registration received for {event['title']}",
                           html_student, reply_to=os.environ.get("ADMIN_EMAIL"))
    else:
        send_email(primary_email, primary_name,
                   f"SCALE — Registration received for {event['title']}",
                   html_student, reply_to=os.environ.get("ADMIN_EMAIL"))

    send_email(body.parent_email, body.parent_name,
               f"SCALE — {primary_name}'s registration for {event['title']}",
               html_parent, reply_to=os.environ.get("ADMIN_EMAIL"))

    admin_html = _email_html_table("New Event Registration", admin_rows)
    notify_admin(f"New registration: {display_name} → {event['title']}", admin_html, reply_to=primary_email)

    return {"ok": True, "registration_id": reg_id, "payment_link": pay_link, "scholarship_link": schol_link}


@api_router.get("/registrations/{reg_id}")
async def get_registration(reg_id: str):
    doc = await db.registrations.find_one({"id": reg_id}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Registration not found")
    return doc


@api_router.get("/admin/registrations")
async def list_registrations(_admin: dict = Depends(require_admin)):
    items = await db.registrations.find({}, {"_id": 0}).sort("created_at", -1).to_list(2000)
    return items


@api_router.post("/forms/event-scholarship")
async def submit_event_scholarship(body: EventScholarshipForm, request: Request):
    event = await db.events.find_one({"id": body.event_id}, {"_id": 0})
    if not event:
        raise HTTPException(status_code=404, detail="Event not found")
    sid = await save_submission("event_scholarship", body.model_dump() | {"event_title": event["title"]})

    # Attach uploaded proof file (if any) — admin-only download link
    file_row = None
    if body.proof_file_id:
        file_row = await db.file_refs.find_one({"id": body.proof_file_id}, {"_id": 0})

    rows = [
        ("Event", event["title"]),
        ("Student", body.name),
        ("School", body.school),
        ("Grade", body.grade),
        ("Email", body.email),
        ("Phone", body.phone),
        ("Parent Name", body.parent_name),
        ("Parent Email", body.parent_email),
        ("Financial Background", body.financial_proof),
        ("Why Participate", body.why_participate),
    ]
    if file_row:
        rows.append(("Proof file", f"{file_row.get('original_filename','(file)')} ({int((file_row.get('size') or 0)/1024)} KB)"))
    admin_html = _email_html_table("Event Scholarship Application", rows,
                                   intro="A new scholarship application has been received. Please review and respond within 5–7 business days.")
    notify_admin(f"Scholarship — {body.name} → {event['title']}", admin_html, reply_to=body.email)

    student_html = _email_html_table(
        "Scholarship Application Received",
        [("Event", event["title"]), ("Status", "Under review")],
        intro=f"Hi {body.name}, we've received your scholarship application for <strong>{event['title']}</strong>. Every application is reviewed with care and confidentiality. We'll respond within 5–7 business days.",
    )
    send_email(body.email, body.name, f"SCALE Scholarship — Application received for {event['title']}", student_html, reply_to=os.environ.get("ADMIN_EMAIL"))

    return {"ok": True, "id": sid}


# ===================== File uploads =====================
MAX_UPLOAD_SIZE = 10 * 1024 * 1024  # 10 MB
MAX_EVENT_FILE_SIZE = 25 * 1024 * 1024  # 25 MB for admin event material uploads
ALLOWED_EXT = {"pdf", "jpg", "jpeg", "png", "webp"}
# Broader set for event materials & student submissions (docs + media)
ALLOWED_MATERIAL_EXT = {
    "pdf", "doc", "docx", "ppt", "pptx", "xls", "xlsx",
    "txt", "md", "csv", "zip",
    "jpg", "jpeg", "png", "webp", "gif",
    "mp4", "mp3", "wav", "m4a",
}
MIME_BY_EXT = {
    "pdf": "application/pdf",
    "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "png": "image/png", "webp": "image/webp", "gif": "image/gif",
    "doc": "application/msword",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "ppt": "application/vnd.ms-powerpoint",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "xls": "application/vnd.ms-excel",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "txt": "text/plain", "md": "text/markdown", "csv": "text/csv",
    "zip": "application/zip",
    "mp4": "video/mp4", "mp3": "audio/mpeg", "wav": "audio/wav", "m4a": "audio/mp4",
}


class FileRef(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    storage_path: str
    original_filename: str
    content_type: str
    size: int
    kind: str = "scholarship_proof"
    created_at: str = Field(default_factory=now_iso)
    is_deleted: bool = False


@api_router.post("/upload/scholarship-proof")
async def upload_scholarship_proof(file: UploadFile = File(...)):
    """Public upload endpoint scoped to scholarship proof documents."""
    original = file.filename or "file"
    ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
    if ext not in ALLOWED_EXT:
        raise HTTPException(status_code=400, detail=f"Unsupported file type .{ext}. Allowed: {', '.join(sorted(ALLOWED_EXT))}")

    data = await file.read()
    if len(data) > MAX_UPLOAD_SIZE:
        raise HTTPException(status_code=400, detail="File larger than 10 MB")
    if len(data) == 0:
        raise HTTPException(status_code=400, detail="Empty file")

    content_type = file.content_type or MIME_BY_EXT.get(ext, "application/octet-stream")
    path = build_upload_path("scholarship", ext)
    try:
        result = put_object(path, data, content_type)
    except Exception as e:
        logger.error(f"Upload failed: {e}")
        raise HTTPException(status_code=503, detail="File storage unavailable. Please try again or paste a link in the text field.")

    ref = FileRef(
        storage_path=result["path"],
        original_filename=original,
        content_type=content_type,
        size=int(result.get("size") or len(data)),
        kind="scholarship_proof",
    )
    await db.file_refs.insert_one(ref.model_dump())
    return {"id": ref.id, "original_filename": original, "size": ref.size}


@api_router.post("/upload/image")
async def upload_public_image(file: UploadFile = File(...), _admin: dict = Depends(require_admin)):
    """Admin-only upload for publicly-displayed images (Community/Team photos +
    galleries). Unlike scholarship proofs, these are served back without auth
    via GET /uploads/{file_id} since they're meant to render on public pages."""
    original = file.filename or "file"
    ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
    if ext not in ALLOWED_EXT:
        raise HTTPException(status_code=400, detail=f"Unsupported image type .{ext}. Allowed: {', '.join(sorted(ALLOWED_EXT))}")

    data = await file.read()
    if len(data) > MAX_UPLOAD_SIZE:
        raise HTTPException(status_code=400, detail="Image larger than 10 MB")
    if len(data) == 0:
        raise HTTPException(status_code=400, detail="Empty file")

    content_type = file.content_type or MIME_BY_EXT.get(ext, "application/octet-stream")
    path = build_upload_path("public-images", ext)
    try:
        result = put_object(path, data, content_type)
    except Exception as e:
        logger.error(f"Image upload failed: {e}")
        raise HTTPException(status_code=503, detail="File storage unavailable. Please try again or paste an image URL directly.")

    ref = FileRef(
        storage_path=result["path"],
        original_filename=original,
        content_type=content_type,
        size=int(result.get("size") or len(data)),
        kind="public_image",
    )
    await db.file_refs.insert_one(ref.model_dump())
    return {"id": ref.id, "original_filename": original, "size": ref.size}


@api_router.get("/uploads/{file_id}")
async def get_public_image(file_id: str):
    """Unauthenticated read for public_image files — used as <img src> on the
    Community/Team pages. Only serves files explicitly tagged public_image."""
    row = await db.file_refs.find_one({"id": file_id, "is_deleted": False, "kind": "public_image"}, {"_id": 0})
    if not row:
        raise HTTPException(status_code=404, detail="Image not found")
    try:
        data, ctype = get_object(row["storage_path"])
    except Exception as e:
        logger.error(f"Public image fetch failed: {e}")
        raise HTTPException(status_code=503, detail="Storage unavailable")
    return Response(content=data, media_type=row.get("content_type") or ctype)


@api_router.get("/admin/files/{file_id}")
async def admin_download_file(file_id: str, _admin: dict = Depends(require_admin)):
    row = await db.file_refs.find_one({"id": file_id, "is_deleted": False}, {"_id": 0})
    if not row:
        raise HTTPException(status_code=404, detail="File not found")
    try:
        data, ctype = get_object(row["storage_path"])
    except Exception as e:
        logger.error(f"Download failed: {e}")
        raise HTTPException(status_code=503, detail="Storage unavailable")
    headers = {"Content-Disposition": f'inline; filename="{row["original_filename"]}"'}
    return Response(content=data, media_type=row.get("content_type") or ctype, headers=headers)


@api_router.get("/admin/files-meta/{file_id}")
async def admin_file_meta(file_id: str, _admin: dict = Depends(require_admin)):
    row = await db.file_refs.find_one({"id": file_id}, {"_id": 0})
    if not row:
        raise HTTPException(status_code=404, detail="File not found")
    return row


# ===================== Courses / LMS (SCALE Courses) =====================
# Coursera-style free courses. Learner identity is a lightweight separate
# signup (name + email -> learner JWT), not the admin/user auth above.
# Course materials (summary/ppt PDFs) reuse the FileRef/storage pattern with
# kind="course_material" and a dedicated public-ish serve endpoint (no auth
# required to read them, same posture as the YouTube video itself).

def _serialize_course(doc: dict) -> dict:
    doc = dict(doc)
    doc.pop("_id", None)
    return doc


async def _with_enrolled(doc: dict) -> dict:
    """Adds `enrolled_count`: the figure the site shows under a course.

    It is the course's `enrolled_base` plus the learners who have enrolled
    since counting began. An enrolment row is created the first time a
    signed-in learner opens the course, so this counts people who actually
    started it, not everyone who ever made an account.

    Only enrolments carrying a `created_at` are added. Enrolment rows did not
    record one before this feature existed, so the handful that predate it —
    several of them staff and automated-test accounts — are left out of the
    tally rather than being guessed at by their email addresses. The base is
    the number as of that moment; everything after it is counted for real.

    Counted on read rather than kept as a running total on the course row: a
    stored counter would need a read-merge-write per enrolment, which this
    data layer cannot do atomically, and it would drift the first time two
    learners joined at once or an enrolment was deleted.
    """
    course = _serialize_course(doc)
    try:
        base = max(0, int(course.get("enrolled_base") or 0))
    except (TypeError, ValueError):
        base = 0
    rows = await db.enrollments.find({"course_id": course["id"]}, {"_id": 0}).to_list(20000)
    course["enrolled_count"] = base + sum(1 for r in rows if r.get("created_at"))
    return course


def _public_lesson(doc: dict) -> dict:
    """Strip correct_index/explanation from quiz questions before sending to
    a non-learner-authenticated or in-progress client — the public course
    detail view shows lesson content but must not leak quiz answers."""
    doc = dict(doc)
    doc.pop("_id", None)
    quiz = doc.get("quiz") or []
    doc["quiz"] = [{"id": q.get("id"), "question": q.get("question"), "options": q.get("options", [])} for q in quiz]
    return doc


@api_router.get("/courses")
async def list_courses():
    items = await db.courses.find({"published": True}, {"_id": 0}).sort("order", 1).to_list(200)
    return [await _with_enrolled(c) for c in items]


@api_router.get("/admin/courses")
async def admin_list_courses(_admin: dict = Depends(require_admin)):
    items = await db.courses.find({}, {"_id": 0}).sort("order", 1).to_list(200)
    return [await _with_enrolled(c) for c in items]


@api_router.post("/admin/courses")
async def create_course(body: Course, _admin: dict = Depends(require_admin)):
    await db.courses.insert_one(body.model_dump())
    return body.model_dump()


@api_router.put("/admin/courses/{course_id}")
async def update_course(course_id: str, body: CourseUpdate, _admin: dict = Depends(require_admin)):
    existing = await db.courses.find_one({"id": course_id})
    if not existing:
        raise HTTPException(status_code=404, detail="Course not found")
    updates = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    if updates:
        await db.courses.update_one({"id": course_id}, {"$set": updates})
    updated = await db.courses.find_one({"id": course_id}, {"_id": 0})
    return _serialize_course(updated)


@api_router.delete("/admin/courses/{course_id}")
async def delete_course(course_id: str, _admin: dict = Depends(require_admin)):
    await db.courses.delete_one({"id": course_id})
    lessons = await db.lessons.find({"course_id": course_id}, {"_id": 0}).to_list(1000)
    for l in lessons:
        await db.lessons.delete_one({"id": l["id"]})
    return {"ok": True}


@api_router.get("/courses/{slug}")
async def get_course(slug: str):
    course = await db.courses.find_one({"slug": slug, "published": True}, {"_id": 0})
    if not course:
        raise HTTPException(status_code=404, detail="Course not found")
    lessons = await db.lessons.find({"course_id": course["id"]}, {"_id": 0}).sort("order", 1).to_list(500)
    course = await _with_enrolled(course)
    course["lessons"] = [_public_lesson(l) for l in lessons]
    return course


@api_router.get("/admin/courses/{course_id}/lessons")
async def admin_list_lessons(course_id: str, _admin: dict = Depends(require_admin)):
    lessons = await db.lessons.find({"course_id": course_id}, {"_id": 0}).sort("order", 1).to_list(500)
    return lessons


@api_router.post("/admin/courses/{course_id}/lessons")
async def create_lesson(course_id: str, body: Lesson, _admin: dict = Depends(require_admin)):
    course = await db.courses.find_one({"id": course_id})
    if not course:
        raise HTTPException(status_code=404, detail="Course not found")
    body.course_id = course_id
    await db.lessons.insert_one(body.model_dump())
    return body.model_dump()


@api_router.put("/admin/lessons/{lesson_id}")
async def update_lesson(lesson_id: str, body: LessonUpdate, _admin: dict = Depends(require_admin)):
    existing = await db.lessons.find_one({"id": lesson_id})
    if not existing:
        raise HTTPException(status_code=404, detail="Lesson not found")
    updates = body.model_dump(exclude_unset=True)
    if "quiz" in updates and updates["quiz"] is not None:
        updates["quiz"] = [q if isinstance(q, dict) else q.model_dump() for q in updates["quiz"]]
    updates = {k: v for k, v in updates.items() if v is not None}
    if updates:
        await db.lessons.update_one({"id": lesson_id}, {"$set": updates})
    updated = await db.lessons.find_one({"id": lesson_id}, {"_id": 0})
    return updated


@api_router.delete("/admin/lessons/{lesson_id}")
async def delete_lesson(lesson_id: str, _admin: dict = Depends(require_admin)):
    await db.lessons.delete_one({"id": lesson_id})
    return {"ok": True}


@api_router.post("/admin/course-materials/upload")
async def upload_course_material(file: UploadFile = File(...), _admin: dict = Depends(require_admin)):
    """Admin-only upload for lesson summary/PPT/quiz PDFs. Served back
    unauthenticated via GET /course-materials/{file_id}, same posture as the
    public_image pattern, since these are meant to be viewable by any
    learner once published."""
    original = file.filename or "file"
    ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
    if ext not in ALLOWED_MATERIAL_EXT:
        raise HTTPException(status_code=400, detail=f"Unsupported file type .{ext}. Allowed: {', '.join(sorted(ALLOWED_MATERIAL_EXT))}")

    data = await file.read()
    if len(data) > MAX_UPLOAD_SIZE:
        raise HTTPException(status_code=400, detail="File larger than 10 MB")
    if len(data) == 0:
        raise HTTPException(status_code=400, detail="Empty file")

    content_type = file.content_type or MIME_BY_EXT.get(ext, "application/octet-stream")
    path = build_upload_path("course-materials", ext)
    try:
        result = put_object(path, data, content_type)
    except Exception as e:
        logger.error(f"Course material upload failed: {e}")
        raise HTTPException(status_code=503, detail="File storage unavailable. Please try again.")

    ref = FileRef(
        storage_path=result["path"],
        original_filename=original,
        content_type=content_type,
        size=int(result.get("size") or len(data)),
        kind="course_material",
    )
    await db.file_refs.insert_one(ref.model_dump())
    return {"id": ref.id, "original_filename": original, "size": ref.size}


@api_router.get("/course-materials/{file_id}")
async def get_course_material(file_id: str):
    row = await db.file_refs.find_one({"id": file_id, "is_deleted": False, "kind": "course_material"}, {"_id": 0})
    if not row:
        raise HTTPException(status_code=404, detail="File not found")
    try:
        data, ctype = get_object(row["storage_path"])
    except Exception as e:
        logger.error(f"Course material fetch failed: {e}")
        raise HTTPException(status_code=503, detail="Storage unavailable")
    headers = {"Content-Disposition": f'inline; filename="{row["original_filename"]}"'}
    return Response(content=data, media_type=row.get("content_type") or ctype, headers=headers)


@api_router.post("/learners/signup")
async def learner_signup(body: LearnerSignup):
    """Upsert-by-email: re-signing up with the same email just logs the
    returning learner back in rather than creating a duplicate, so their
    existing progress/enrollments stay attached to the same learner id."""
    email = body.email.strip().lower()
    existing = await db.learners.find_one({"email": email})
    if existing:
        if body.name.strip() and body.name.strip() != existing.get("name"):
            await db.learners.update_one({"id": existing["id"]}, {"$set": {"name": body.name.strip()}})
            existing["name"] = body.name.strip()
        learner = existing
    else:
        learner = Learner(name=body.name.strip(), email=email).model_dump()
        await db.learners.insert_one(learner)
    token = create_token(learner["id"], "learner")
    return {"token": token, "learner": {"id": learner["id"], "name": learner["name"], "email": learner["email"]}}


@api_router.get("/learners/me")
async def learner_me(learner: dict = Depends(get_current_learner)):
    return {"id": learner["id"], "name": learner["name"], "email": learner["email"]}


async def _get_or_create_enrollment(learner_id: str, course_id: str) -> dict:
    eid = f"{learner_id}_{course_id}"
    enr = await db.enrollments.find_one({"id": eid})
    if not enr:
        # created_at is what the public enrolment tally counts (see
        # _with_enrolled); rows written before it existed are deliberately
        # not counted.
        enr = {
            "id": eid,
            "learner_id": learner_id,
            "course_id": course_id,
            "progress": {},
            "completed_at": None,
            "created_at": now_iso(),
        }
        await db.enrollments.insert_one(enr)
    return enr


@api_router.get("/courses/{slug}/progress")
async def get_course_progress(slug: str, learner: dict = Depends(get_current_learner)):
    course = await db.courses.find_one({"slug": slug})
    if not course:
        raise HTTPException(status_code=404, detail="Course not found")
    enr = await _get_or_create_enrollment(learner["id"], course["id"])
    return {"progress": enr.get("progress", {}), "completed_at": enr.get("completed_at")}


@api_router.post("/lessons/{lesson_id}/quiz/submit")
async def submit_quiz(lesson_id: str, body: QuizSubmitIn, learner: dict = Depends(get_current_learner)):
    lesson = await db.lessons.find_one({"id": lesson_id})
    if not lesson:
        raise HTTPException(status_code=404, detail="Lesson not found")
    quiz = lesson.get("quiz") or []
    if not quiz:
        raise HTTPException(status_code=400, detail="This lesson has no quiz")

    answers = body.answers or []
    correct_flags = []
    for i, q in enumerate(quiz):
        chosen = answers[i] if i < len(answers) else None
        correct_flags.append(chosen == q.get("correct_index"))
    num_correct = sum(1 for c in correct_flags if c)
    score_pct = round(100 * num_correct / len(quiz))
    passing_pct = lesson.get("passing_pct", 60)
    passed = score_pct >= passing_pct

    course_id = lesson["course_id"]
    enr = await _get_or_create_enrollment(learner["id"], course_id)
    progress = dict(enr.get("progress", {}))
    prior = progress.get(lesson_id, {})
    best = max(score_pct, prior.get("best_score_pct", 0))
    progress[lesson_id] = {
        "best_score_pct": best,
        "passed": bool(prior.get("passed") or passed),
        "attempts": prior.get("attempts", 0) + 1,
        "last_attempt_at": now_iso(),
    }
    update_fields = {"progress": progress}

    # Certificate eligibility: every lesson in the course must be passed
    # (not just an average) — check this on every submit so completed_at is
    # stamped the moment the LAST required lesson first passes, using the
    # actual completion date (not later re-download date).
    if not enr.get("completed_at"):
        all_lessons = await db.lessons.find({"course_id": course_id}, {"_id": 0}).to_list(500)
        all_passed = len(all_lessons) > 0 and all(
            progress.get(l["id"], {}).get("passed") for l in all_lessons
        )
        if all_passed:
            update_fields["completed_at"] = now_iso()

    await db.enrollments.update_one({"id": enr["id"]}, {"$set": update_fields})

    correct_indices = [q.get("correct_index") for q in quiz]
    explanations = [q.get("explanation") for q in quiz]
    return {
        "score_pct": score_pct,
        "passed": passed,
        "passing_pct": passing_pct,
        "num_correct": num_correct,
        "num_questions": len(quiz),
        "correct_indices": correct_indices,
        "explanations": explanations,
        "correct_flags": correct_flags,
    }


@api_router.get("/courses/{slug}/certificate")
async def get_certificate(slug: str, learner: dict = Depends(get_current_learner)):
    course = await db.courses.find_one({"slug": slug})
    if not course:
        raise HTTPException(status_code=404, detail="Course not found")
    enr = await db.enrollments.find_one({"id": f"{learner['id']}_{course['id']}"})
    if not enr or not enr.get("completed_at"):
        raise HTTPException(status_code=403, detail="Certificate not yet unlocked — pass every lesson's quiz (60%+) first.")

    # The certificate is drawn from the course row now, not from per-course
    # artwork, so any published course can issue one. The only way this fails
    # is a deployment missing backend/assets/, which is a server fault, not
    # something the learner did.
    if not certificate_assets_ready():
        raise HTTPException(status_code=500, detail="Certificate assets are missing on the server.")

    completed_dt = datetime.fromisoformat(enr["completed_at"].replace("Z", "+00:00"))
    date_str = completed_dt.strftime("%d %B %Y")
    pdf_bytes = generate_certificate(
        slug,
        learner["name"],
        date_str,
        course_title=course.get("title") or "",
        course_order=course.get("order", 1),
    )
    # Name the file per course, so a learner who finishes more than one does
    # not end up with "SCALE-Certificate-Name.pdf" and "...(1).pdf" and no way
    # to tell them apart. Matches the "SCALE Course N" wording on the artwork.
    safe_name = learner["name"].replace(" ", "-")
    filename = f"SCALE-Course-{course.get('order', 1)}-Certificate-{safe_name}.pdf"
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    return Response(content=pdf_bytes, media_type="application/pdf", headers=headers)


# ===================== Who is taking the courses =====================
@api_router.get("/admin/enrollments")
async def admin_list_enrollments(_admin: dict = Depends(require_admin)):
    """Every learner enrolled in every course, with how far they have got.

    The public course page shows `enrolled_base` + real sign-ups (see
    _with_enrolled), which is the number for visitors. This is the other
    view: the actual people, by name, for whoever is running the course.

    Read in four queries and joined here rather than per course, since the
    data layer has no joins and a per-course loop would be one query each.
    """
    courses = await db.courses.find({}, {"_id": 0}).to_list(500)
    enrollments = await db.enrollments.find({}, {"_id": 0}).to_list(20000)
    learners = await db.learners.find({}, {"_id": 0}).to_list(20000)
    lessons = await db.lessons.find({}, {"_id": 0}).to_list(2000)

    by_learner = {l["id"]: l for l in learners}
    lessons_per_course: dict = {}
    for lsn in lessons:
        lessons_per_course.setdefault(lsn.get("course_id"), []).append(lsn)

    rows_per_course: dict = {}
    for enr in enrollments:
        rows_per_course.setdefault(enr.get("course_id"), []).append(enr)

    out = []
    for course in sorted(courses, key=lambda c: c.get("order") or 0):
        course_lessons = lessons_per_course.get(course["id"], [])
        lesson_ids = [l["id"] for l in course_lessons]
        people = []
        for enr in rows_per_course.get(course["id"], []):
            learner = by_learner.get(enr.get("learner_id"))
            if not learner:
                # A learner row deleted out from under its enrolment. Skip it
                # rather than show a nameless line.
                continue
            progress = enr.get("progress") or {}
            attempts = [p.get("last_attempt_at") for p in progress.values()
                        if isinstance(p, dict) and p.get("last_attempt_at")]
            people.append({
                "learner_id": learner["id"],
                "name": learner.get("name") or "",
                "email": learner.get("email") or "",
                "enrolled_at": enr.get("created_at"),
                "lessons_passed": sum(1 for lid in lesson_ids
                                      if (progress.get(lid) or {}).get("passed")),
                "lesson_count": len(lesson_ids),
                "completed_at": enr.get("completed_at"),
                "last_active_at": max(attempts) if attempts else None,
            })

        # Newest first, and enrolments written before created_at existed last.
        people.sort(key=lambda p: p["enrolled_at"] or "", reverse=True)
        out.append({
            "course_id": course["id"],
            "title": course.get("title") or "Untitled course",
            "slug": course.get("slug"),
            "order": course.get("order") or 0,
            "lesson_count": len(lesson_ids),
            "enrolled_base": int(course.get("enrolled_base") or 0),
            "learner_count": len(people),
            "completed_count": sum(1 for p in people if p["completed_at"]),
            "learners": people,
        })
    return out


@api_router.get("/submissions")
async def list_submissions(_admin: dict = Depends(require_admin)):
    items = await db.submissions.find({}, {"_id": 0}).sort("created_at", -1).to_list(2000)
    return items


@api_router.delete("/submissions/{sid}")
async def delete_submission(sid: str, _admin: dict = Depends(require_admin)):
    await db.submissions.delete_one({"id": sid})
    return {"ok": True}


# ===================== Tally form responses =====================
# The /apply form is a Tally form rather than one of ours, so its responses
# live in Tally, not in this database. Rather than ask an admin to keep a
# second login, we read them back through Tally's API and show them in the
# admin area beside our own submissions.
#
# Read-only: nothing here writes to Tally. Needs TALLY_API_KEY in the
# environment (Tally > Settings > API keys). Without it the endpoint reports
# itself as unconfigured and the admin page explains what to add, which is
# why a missing key is a 200 and not an error.
TALLY_API_BASE = "https://api.tally.so"
# Pin the API version, so a later change at Tally's end cannot quietly
# reshape the response. 2025-02-01 is the version that added pagination
# metadata to the list endpoints.
TALLY_API_VERSION = "2025-02-01"
# The form behind /apply. Must match the embed in frontend/src/pages/ApplyPage.jsx.
TALLY_FORM_ID = (os.environ.get("TALLY_FORM_ID") or "9NdL2E").strip()
# Tally allows 100 requests a minute and the admin page refetches on every
# visit to the tab, so hold the last answer briefly.
_TALLY_CACHE: dict = {"at": None, "payload": None}
_TALLY_CACHE_SECONDS = 60


def _tally_answer_text(resp: dict) -> str:
    """One response as a single line of text.

    Tally hands us both `answer` (typed: a string, a number, a list of option
    ids, ...) and `formattedAnswer` (the same thing as the form would show
    it). We want the second wherever it exists - it already resolves a
    multiple-choice answer to the option's label, which `answer` does not.
    """
    formatted = resp.get("formattedAnswer")
    if isinstance(formatted, str) and formatted.strip():
        return formatted.strip()

    def render(value) -> str:
        if value is None:
            return ""
        if isinstance(value, bool):
            return "Yes" if value else "No"
        if isinstance(value, (int, float)):
            return str(value)
        if isinstance(value, str):
            return value.strip()
        if isinstance(value, list):
            return ", ".join(x for x in (render(v) for v in value) if x)
        if isinstance(value, dict):
            for key in ("text", "label", "title", "name", "value", "url"):
                if isinstance(value.get(key), str) and value[key].strip():
                    return value[key].strip()
            return ""
        return str(value)

    return render(resp.get("answer"))


async def _fetch_tally_submissions() -> dict:
    """Everything submitted to the Tally form, flattened for the admin table.

    Returns the same shape whether or not the integration is set up: the
    `configured` flag and, when it is False, a `reason` the admin page turns
    into setup instructions.
    """
    api_key = (os.environ.get("TALLY_API_KEY") or "").strip()
    if not api_key:
        return {"configured": False, "reason": "no_api_key", "form_id": TALLY_FORM_ID}

    headers = {
        "Authorization": f"Bearer {api_key}",
        "tally-version": TALLY_API_VERSION,
    }
    url = f"{TALLY_API_BASE}/forms/{TALLY_FORM_ID}/submissions"

    questions: List[dict] = []
    rows: List[dict] = []
    totals: dict = {}
    truncated = False
    # 10 pages of 100 is 1000 responses, far more than this form will see,
    # and it bounds the work if something ever goes wrong upstream.
    max_pages = 10

    async with httpx.AsyncClient(timeout=20.0) as client:
        for page in range(1, max_pages + 1):
            r = await client.get(url, headers=headers,
                                 params={"page": page, "limit": 100, "filter": "all"})
            if r.status_code in (401, 403):
                return {"configured": False, "reason": "unauthorized", "form_id": TALLY_FORM_ID}
            if r.status_code == 404:
                return {"configured": False, "reason": "form_not_found", "form_id": TALLY_FORM_ID}
            if r.status_code == 429:
                raise HTTPException(status_code=429,
                                    detail="Tally is rate limiting us. Try again in a minute.")
            if r.status_code >= 400:
                logger.warning("Tally API %s on page %s: %s", r.status_code, page, r.text[:300])
                raise HTTPException(status_code=502, detail=f"Tally API error {r.status_code}")

            data = r.json()
            if page == 1:
                totals = data.get("totalNumberOfSubmissionsPerFilter") or {}
                for q in data.get("questions") or []:
                    if q.get("isDeleted"):
                        continue
                    questions.append({
                        "id": q.get("id"),
                        "title": (q.get("title") or "").strip() or "Untitled question",
                        "type": q.get("type"),
                    })

            for sub in data.get("submissions") or []:
                answers = {}
                for resp in sub.get("responses") or []:
                    text = _tally_answer_text(resp)
                    if text:
                        answers[resp.get("questionId")] = text
                rows.append({
                    "id": sub.get("id"),
                    "submitted_at": sub.get("submittedAt"),
                    "completed": bool(sub.get("isCompleted")),
                    "answers": answers,
                })

            if not data.get("hasMore"):
                break
            if page == max_pages:
                truncated = True

    # Drop questions nobody ever answered - a Tally form carries layout
    # blocks and hidden fields through this list too, and an always-empty
    # column is just noise in the table.
    answered = {qid for row in rows for qid in row["answers"]}
    questions = [q for q in questions if q["id"] in answered]

    return {
        "configured": True,
        "form_id": TALLY_FORM_ID,
        "form_url": f"https://tally.so/forms/{TALLY_FORM_ID}/submissions",
        "questions": questions,
        "submissions": rows,
        "totals": totals,
        "truncated": truncated,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
    }


@api_router.get("/tally/submissions")
async def list_tally_submissions(refresh: bool = False, _admin: dict = Depends(require_admin)):
    now = datetime.now(timezone.utc)
    cached_at = _TALLY_CACHE["at"]
    if (not refresh and cached_at
            and (now - cached_at).total_seconds() < _TALLY_CACHE_SECONDS
            and _TALLY_CACHE["payload"]):
        return {**_TALLY_CACHE["payload"], "cached": True}

    payload = await _fetch_tally_submissions()
    _TALLY_CACHE["at"] = now
    _TALLY_CACHE["payload"] = payload
    return {**payload, "cached": False}


# ===================== Event materials + post-registration hub =====================
class EventMaterialLink(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    label: str
    url: str


class EventMaterialDocument(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    label: str  # human-friendly display name (admin overridable)
    file_id: str  # references file_refs.id
    filename: str
    content_type: str
    size: int = 0


class EventMaterials(BaseModel):
    notes: str = ""  # free-form instructions rendered as preserved-whitespace
    links: List[EventMaterialLink] = []
    documents: List[EventMaterialDocument] = []
    updated_at: str = Field(default_factory=now_iso)


class EventMaterialsUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    notes: Optional[str] = None
    links: Optional[List[EventMaterialLink]] = None
    documents: Optional[List[EventMaterialDocument]] = None


async def _require_paid_registration(event_id: str, reg_id: str) -> dict:
    """Gate helper: returns the paid registration for this event, else raises.
    Used to authorize student-facing access to post-registration materials."""
    if not reg_id:
        raise HTTPException(status_code=401, detail="Missing reg_id")
    reg = await db.registrations.find_one({"id": reg_id}, {"_id": 0})
    if not reg:
        raise HTTPException(status_code=404, detail="Registration not found")
    if reg.get("event_id") != event_id:
        raise HTTPException(status_code=403, detail="Registration does not belong to this event")
    if reg.get("payment_status") != "paid":
        raise HTTPException(
            status_code=402,  # Payment Required — frontend interprets this
            detail="Complete your payment to access event materials",
        )
    return reg


def _is_admin_request(authorization: str | None) -> bool:
    """Lightweight admin check for dual-gated endpoints (admin OR paid student)."""
    if not authorization or not authorization.startswith("Bearer "):
        return False
    token = authorization.split(" ", 1)[1]
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALG])
        return payload.get("role") == "admin" or bool(payload.get("is_admin"))
    except Exception:
        return False


@api_router.get("/events/{event_id}/materials")
async def get_event_materials(event_id: str, reg_id: str | None = None, request: Request = None):
    """Gated read: admin OR paid registrant for this event can fetch materials.
    Exception: events flagged public_materials=True (free, no-registration
    events like the case competition) skip the gate entirely."""
    event = await db.events.find_one({"id": event_id}, {"_id": 0})
    if not event:
        raise HTTPException(status_code=404, detail="Event not found")
    if not event.get("public_materials") and not _is_admin_request(request.headers.get("authorization") if request else None):
        await _require_paid_registration(event_id, reg_id or "")
    materials = event.get("materials") or {}
    # Normalise defaults so frontend can render without null-checks.
    return {
        "event_id": event_id,
        "event_title": event.get("title", ""),
        "event_date": event.get("date", ""),
        "event_location": event.get("location", ""),
        "event_description": event.get("description", ""),
        "notes": materials.get("notes", ""),
        "links": materials.get("links", []),
        "documents": materials.get("documents", []),
        "updated_at": materials.get("updated_at"),
    }


@api_router.put("/events/{event_id}/materials")
async def update_event_materials(
    event_id: str,
    body: EventMaterialsUpdate,
    _admin: dict = Depends(require_admin),
):
    event = await db.events.find_one({"id": event_id}, {"_id": 0})
    if not event:
        raise HTTPException(status_code=404, detail="Event not found")
    current = event.get("materials") or {}
    patch = body.model_dump(exclude_unset=True)
    # Re-serialise nested pydantic models → dicts
    if "links" in patch and patch["links"] is not None:
        patch["links"] = [EventMaterialLink(**lk).model_dump() if not isinstance(lk, dict) else lk for lk in patch["links"]]
    if "documents" in patch and patch["documents"] is not None:
        patch["documents"] = [EventMaterialDocument(**d).model_dump() if not isinstance(d, dict) else d for d in patch["documents"]]
    next_materials = {**current, **patch, "updated_at": now_iso()}
    await db.events.update_one({"id": event_id}, {"$set": {"materials": next_materials}})
    return next_materials


@api_router.post("/events/{event_id}/files")
async def upload_event_file(
    event_id: str,
    file: UploadFile = File(...),
    _admin: dict = Depends(require_admin),
):
    """Admin-only upload for event material documents. Uses broader allowlist
    than scholarship proofs (25 MB cap, doc/ppt/video allowed)."""
    event = await db.events.find_one({"id": event_id}, {"_id": 0})
    if not event:
        raise HTTPException(status_code=404, detail="Event not found")
    original = file.filename or "file"
    ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
    if ext not in ALLOWED_MATERIAL_EXT:
        raise HTTPException(status_code=400, detail=f"Unsupported file type .{ext}. Allowed: {', '.join(sorted(ALLOWED_MATERIAL_EXT))}")
    data = await file.read()
    if len(data) > MAX_EVENT_FILE_SIZE:
        raise HTTPException(status_code=400, detail="File larger than 25 MB")
    if len(data) == 0:
        raise HTTPException(status_code=400, detail="Empty file")
    content_type = file.content_type or MIME_BY_EXT.get(ext, "application/octet-stream")
    path = build_upload_path(f"events/{event_id}/material", ext)
    try:
        result = put_object(path, data, content_type)
    except Exception as e:
        logger.error(f"Event file upload failed: {e}")
        raise HTTPException(status_code=503, detail="File storage unavailable")
    ref = FileRef(
        storage_path=result["path"],
        original_filename=original,
        content_type=content_type,
        size=int(result.get("size") or len(data)),
        kind="event_material",
    )
    await db.file_refs.insert_one(ref.model_dump())
    return {
        "id": ref.id,
        "file_id": ref.id,
        "filename": original,
        "content_type": content_type,
        "size": ref.size,
    }


@api_router.get("/events/{event_id}/files/{file_id}/download")
async def download_event_file(
    event_id: str,
    file_id: str,
    reg_id: str | None = None,
    request: Request = None,
):
    """Gated: admin OR paid registrant can download an event material file."""
    event = await db.events.find_one({"id": event_id}, {"_id": 0})
    if not event:
        raise HTTPException(status_code=404, detail="Event not found")
    materials = event.get("materials") or {}
    document_ids = {d.get("file_id") for d in (materials.get("documents") or [])}
    if file_id not in document_ids:
        raise HTTPException(status_code=404, detail="File not attached to this event")
    if not event.get("public_materials") and not _is_admin_request(request.headers.get("authorization") if request else None):
        await _require_paid_registration(event_id, reg_id or "")
    row = await db.file_refs.find_one({"id": file_id, "is_deleted": False}, {"_id": 0})
    if not row:
        raise HTTPException(status_code=404, detail="File not found")
    try:
        data, ctype = get_object(row["storage_path"])
    except Exception as e:
        logger.error(f"Event file download failed: {e}")
        raise HTTPException(status_code=503, detail="Storage unavailable")
    headers = {"Content-Disposition": f'inline; filename="{row["original_filename"]}"'}
    return Response(content=data, media_type=row.get("content_type") or ctype, headers=headers)


# ------ Student submissions ------
class EventSubmissionFile(BaseModel):
    file_id: str
    filename: str
    content_type: str = ""
    size: int = 0


class EventSubmissionIn(BaseModel):
    registration_id: str
    text_response: str = ""
    files: List[EventSubmissionFile] = []


class EventSubmission(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    event_id: str
    registration_id: str
    student_name: str = ""
    student_email: str = ""
    student_school: str = ""
    text_response: str = ""
    files: List[EventSubmissionFile] = []
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


@api_router.post("/events/{event_id}/submission-files")
async def upload_submission_file(
    event_id: str,
    reg_id: str,
    file: UploadFile = File(...),
):
    """Student-facing upload, gated on paid registration. Returns a file_id the
    student then attaches when calling POST /events/{id}/submissions."""
    await _require_paid_registration(event_id, reg_id)
    original = file.filename or "file"
    ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
    if ext not in ALLOWED_MATERIAL_EXT:
        raise HTTPException(status_code=400, detail=f"Unsupported file type .{ext}. Allowed: {', '.join(sorted(ALLOWED_MATERIAL_EXT))}")
    data = await file.read()
    if len(data) > MAX_EVENT_FILE_SIZE:
        raise HTTPException(status_code=400, detail="File larger than 25 MB")
    if len(data) == 0:
        raise HTTPException(status_code=400, detail="Empty file")
    content_type = file.content_type or MIME_BY_EXT.get(ext, "application/octet-stream")
    path = build_upload_path(f"events/{event_id}/submissions/{reg_id}", ext)
    try:
        result = put_object(path, data, content_type)
    except Exception as e:
        logger.error(f"Submission upload failed: {e}")
        raise HTTPException(status_code=503, detail="File storage unavailable")
    ref = FileRef(
        storage_path=result["path"],
        original_filename=original,
        content_type=content_type,
        size=int(result.get("size") or len(data)),
        kind="event_submission",
    )
    await db.file_refs.insert_one(ref.model_dump())
    return {
        "file_id": ref.id,
        "filename": original,
        "content_type": content_type,
        "size": ref.size,
    }


@api_router.post("/events/{event_id}/submissions")
async def submit_to_event(event_id: str, body: EventSubmissionIn):
    """Create-or-update a registrant's submission for this event. One submission
    per registration — subsequent posts overwrite the previous text + files."""
    reg = await _require_paid_registration(event_id, body.registration_id)
    existing = await db.event_submissions.find_one(
        {"event_id": event_id, "registration_id": body.registration_id},
        {"_id": 0},
    )
    now = now_iso()
    if existing:
        await db.event_submissions.update_one(
            {"id": existing["id"]},
            {"$set": {
                "text_response": body.text_response,
                "files": [f.model_dump() for f in body.files],
                "updated_at": now,
            }},
        )
        sub_id = existing["id"]
        action = "updated"
    else:
        sub = EventSubmission(
            event_id=event_id,
            registration_id=body.registration_id,
            student_name=reg.get("name", ""),
            student_email=reg.get("email", ""),
            student_school=reg.get("school", ""),
            text_response=body.text_response,
            files=[f.model_dump() for f in body.files],
        )
        await db.event_submissions.insert_one(sub.model_dump())
        sub_id = sub.id
        action = "created"
    # Notify admin
    try:
        event = await db.events.find_one({"id": event_id}, {"_id": 0})
        rows = [
            ("Event", event.get("title", "") if event else event_id),
            ("Student", reg.get("name", "")),
            ("Email", reg.get("email", "")),
            ("School", reg.get("school", "")),
            ("Action", action),
            ("Text", (body.text_response or "(none)")[:800]),
            ("Attachments", str(len(body.files))),
        ]
        notify_admin(
            f"SCALE — {action.title()} submission: {reg.get('name', '')} → {event.get('title', '') if event else event_id}",
            _email_html_table("Event Submission", rows),
            reply_to=reg.get("email"),
        )
    except Exception as e:
        logger.warning(f"Admin notify for submission failed: {e}")
    return {"ok": True, "id": sub_id, "action": action}


@api_router.get("/events/{event_id}/submissions/mine")
async def get_my_submission(event_id: str, reg_id: str):
    """Student fetches their own submission (if any)."""
    await _require_paid_registration(event_id, reg_id)
    sub = await db.event_submissions.find_one(
        {"event_id": event_id, "registration_id": reg_id},
        {"_id": 0},
    )
    return sub or {"exists": False}


@api_router.get("/admin/events/{event_id}/submissions")
async def admin_list_event_submissions(event_id: str, _admin: dict = Depends(require_admin)):
    items = await db.event_submissions.find({"event_id": event_id}, {"_id": 0}).sort("created_at", -1).to_list(5000)
    return items


@api_router.get("/admin/events/{event_id}/submissions/export")
async def admin_export_event_submissions(event_id: str, _admin: dict = Depends(require_admin)):
    """Stream a CSV of all submissions for this event. Includes file download
    URLs so admin can click through in Excel/Sheets."""
    items = await db.event_submissions.find({"event_id": event_id}, {"_id": 0}).sort("created_at", -1).to_list(5000)
    import csv as _csv
    import io as _io
    buf = _io.StringIO()
    w = _csv.writer(buf)
    w.writerow([
        "submission_id", "created_at", "updated_at",
        "student_name", "student_email", "student_school",
        "registration_id",
        "text_response", "file_count", "file_names", "file_ids",
    ])
    for it in items:
        files = it.get("files") or []
        w.writerow([
            it.get("id", ""), it.get("created_at", ""), it.get("updated_at", ""),
            it.get("student_name", ""), it.get("student_email", ""), it.get("student_school", ""),
            it.get("registration_id", ""),
            (it.get("text_response") or "").replace("\r", " ").replace("\n", " "),
            len(files),
            "; ".join(f.get("filename", "") for f in files),
            "; ".join(f.get("file_id", "") for f in files),
        ])
    csv_bytes = buf.getvalue().encode("utf-8-sig")
    return Response(
        content=csv_bytes,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="event-{event_id}-submissions.csv"'},
    )


# ===================== Cashfree payments =====================
# Cashfree Payment Gateway v3 (2023-08-01 API). UPI-first, supports cards,
# netbanking, wallets. Amounts sent in rupees (not paise) in API payloads; our
# internal bookkeeping still uses both.
#
# Flow:
#   1) Backend creates an Order with Cashfree → receives `payment_session_id`.
#   2) Frontend opens hosted drop-in (`cashfree-js` SDK) with the session id.
#      Cashfree redirects back to `/payment-success?session_id=<order_id>&reg=<reg_id>`.
#   3) Frontend polls `GET /api/payments/status/{order_id}` which fetches from
#      Cashfree's Get-Order API to confirm actual payment status. When paid,
#      marks the registration paid + sends confirmation emails.
#   4) Webhook at `/api/webhook/cashfree` handles async reconciliation. Signature
#      is HMAC-SHA256 over `timestamp + raw_body` (NOT just the body like Razorpay).
import hmac as _hmac
import hashlib as _hashlib


def _cashfree_env() -> str:
    raw = (os.environ.get("CASHFREE_ENV") or "TEST").strip().upper()
    if raw in {"TEST", "SANDBOX"}:
        return "TEST"
    if raw in {"PROD", "PRODUCTION", "LIVE"}:
        return "PROD"
    return "TEST"


def _cashfree_base_url() -> str:
    env = _cashfree_env()
    return "https://sandbox.cashfree.com" if env == "TEST" else "https://api.cashfree.com"


def _cashfree_headers() -> dict:
    app_id = os.environ.get("CASHFREE_APP_ID")
    secret = os.environ.get("CASHFREE_SECRET_KEY")
    if not app_id or not secret:
        raise HTTPException(
            status_code=503,
            detail="Payment gateway not configured. Admin must set CASHFREE_APP_ID and CASHFREE_SECRET_KEY.",
        )
    return {
        "x-client-id": app_id,
        "x-client-secret": secret,
        "x-api-version": "2023-08-01",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


class CreateOrderRequest(BaseModel):
    registration_id: str


@api_router.post("/payments/create-order")
async def create_payment_order(body: CreateOrderRequest, request: Request):
    """Create a Cashfree Order for a registration. Idempotent — if a 'created'
    order already exists for this registration, return the same payment session."""
    reg = await db.registrations.find_one({"id": body.registration_id}, {"_id": 0})
    if not reg:
        raise HTTPException(status_code=404, detail="Registration not found")
    if reg.get("payment_status") == "paid":
        raise HTTPException(status_code=400, detail="Registration already paid")

    event = await db.events.find_one({"id": reg["event_id"]}, {"_id": 0})
    if not event:
        raise HTTPException(status_code=404, detail="Event not found")

    amount_inr = float(event.get("price_inr", 500.0))
    amount_paise = int(round(amount_inr * 100))

    # Warm credentials first so idempotency path can't return unconfigured gateway.
    headers = _cashfree_headers()

    # Idempotency: reuse an existing unpaid order if present.
    existing = await db.payment_transactions.find_one(
        {"registration_id": body.registration_id, "payment_status": {"$in": ["created", "initiated"]}},
        {"_id": 0},
    )
    if existing and existing.get("session_id") and (existing.get("metadata") or {}).get("payment_session_id"):
        meta = existing.get("metadata") or {}
        return {
            "order_id": existing["session_id"],
            "payment_session_id": meta.get("payment_session_id"),
            "amount_paise": amount_paise,
            "amount_inr": amount_inr,
            "currency": "INR",
            "env": _cashfree_env(),
            "registration_id": body.registration_id,
        }

    # Cashfree requires a merchant-generated order id ≤ 50 chars.
    order_id = f"scale_{body.registration_id[:20]}_{uuid.uuid4().hex[:8]}"
    origin = _resolve_public_origin(request)
    backend_origin = _resolve_backend_origin(request)
    return_url = f"{origin}/payment-success?session_id={order_id}&reg={body.registration_id}"
    notify_url = f"{backend_origin}/api/webhook/cashfree"

    payload = {
        "order_id": order_id,
        "order_amount": round(amount_inr, 2),
        "order_currency": "INR",
        "customer_details": {
            "customer_id": f"scale_reg_{body.registration_id[:30]}",
            "customer_name": (reg.get("name") or "SCALE Participant")[:60],
            "customer_email": reg.get("email") or "support@scale.org.in",
            # Cashfree requires a phone number in a valid format.
            "customer_phone": (reg.get("phone") or "9999999999").replace(" ", "")[:15],
        },
        "order_meta": {
            "return_url": return_url,
            "notify_url": notify_url,
            "payment_methods": "upi,cc,dc,nb,app,paylater",
        },
        "order_note": f"SCALE — {event.get('title', '')}"[:200],
    }
    try:
        resp = requests.post(
            f"{_cashfree_base_url()}/pg/orders",
            json=payload, headers=headers, timeout=15,
        )
    except Exception as e:
        logger.error(f"Cashfree order create network error: {e}")
        raise HTTPException(status_code=502, detail="Payment gateway unreachable. Please try again.")
    if resp.status_code >= 400:
        logger.error(f"Cashfree order create failed [{resp.status_code}]: {resp.text[:400]}")
        raise HTTPException(status_code=502, detail="Could not create payment order.")
    data = resp.json()
    payment_session_id = data.get("payment_session_id")
    if not payment_session_id:
        logger.error(f"Cashfree response missing payment_session_id: {data}")
        raise HTTPException(status_code=502, detail="Invalid gateway response.")

    tx = PaymentTransaction(
        session_id=order_id,  # we use Cashfree order_id as our session id
        registration_id=body.registration_id,
        event_id=reg["event_id"],
        amount=amount_inr,
        currency="inr",
        payment_status="created",
        metadata={
            "registration_id": body.registration_id,
            "event_id": reg["event_id"],
            "student_email": reg.get("email", ""),
            "cashfree_order_id": order_id,
            "payment_session_id": payment_session_id,
            "amount_paise": amount_paise,
        },
    )
    await db.payment_transactions.insert_one(tx.model_dump())

    return {
        "order_id": order_id,
        "payment_session_id": payment_session_id,
        "amount_paise": amount_paise,
        "amount_inr": amount_inr,
        "currency": "INR",
        "env": _cashfree_env(),
        "registration_id": body.registration_id,
    }


async def _mark_registration_paid(reg_id: str, amount_inr: float, payment_id: str) -> None:
    """Idempotent: mark registration paid + send confirmation emails. Safe to
    call from both /payments/status (foreground) and /webhook/cashfree (async)."""
    reg = await db.registrations.find_one({"id": reg_id}, {"_id": 0})
    if not reg or reg.get("payment_status") == "paid":
        return
    await db.registrations.update_one(
        {"id": reg_id}, {"$set": {"payment_status": "paid", "paid_at": now_iso(), "cashfree_payment_id": payment_id}}
    )
    event = await db.events.find_one({"id": reg.get("event_id")}, {"_id": 0})
    rows = [
        ("Event", event["title"] if event else "-"),
        ("Student", reg.get("name", "-")),
        ("Amount", f"₹{int(amount_inr)}"),
        ("Cashfree Payment ID", payment_id),
        ("Status", "PAID ✓"),
    ]
    html = _email_html_table(
        "Payment Confirmed",
        rows,
        intro=f"Hi {reg.get('name', '')}, your payment for <strong>{event['title'] if event else ''}</strong> has been confirmed. We'll be in touch with event details closer to the date.",
    )
    if reg.get("email"):
        send_email(reg["email"], reg.get("name", ""), "SCALE — Payment Confirmed ✓", html)
    if reg.get("parent_email"):
        send_email(reg["parent_email"], reg.get("parent_name", ""), f"SCALE — Payment Confirmed for {reg.get('name', '')}", html)
    notify_admin(f"PAID — {reg.get('name', '')} → {event['title'] if event else ''}", html)


@api_router.get("/payments/status/{order_id}")
async def get_payment_status(order_id: str):
    """Status check used by PaymentSuccessPage polling. Calls Cashfree's
    Get-Order API to fetch the authoritative state, then reconciles our DB."""
    tx = await db.payment_transactions.find_one({"session_id": order_id}, {"_id": 0})
    if not tx:
        raise HTTPException(status_code=404, detail="Order not found")

    # Short-circuit if already paid — no need to call gateway.
    if tx.get("payment_status") == "paid":
        return {
            "payment_status": "paid",
            "status": "paid",
            "amount": tx.get("amount"),
            "currency": tx.get("currency", "inr"),
        }

    headers = _cashfree_headers()
    try:
        resp = requests.get(f"{_cashfree_base_url()}/pg/orders/{order_id}", headers=headers, timeout=10)
    except Exception as e:
        logger.warning(f"Cashfree status fetch network error: {e}")
        return {
            "payment_status": tx.get("payment_status", "created"),
            "status": tx.get("status", "open"),
            "amount": tx.get("amount"),
            "currency": tx.get("currency", "inr"),
            "note": "pending_external_confirmation",
        }
    if resp.status_code == 404:
        raise HTTPException(status_code=404, detail="Order not found at gateway")
    if resp.status_code >= 400:
        logger.error(f"Cashfree status error [{resp.status_code}]: {resp.text[:300]}")
        return {
            "payment_status": tx.get("payment_status", "created"),
            "status": tx.get("status", "open"),
            "amount": tx.get("amount"),
            "currency": tx.get("currency", "inr"),
            "note": "pending_external_confirmation",
        }
    data = resp.json()
    order_status = data.get("order_status")  # PAID, ACTIVE, EXPIRED, TERMINATED, TERMINATION_REQUESTED
    # Normalise to our internal vocabulary.
    if order_status == "PAID":
        new_payment_status, new_status = "paid", "captured"
    elif order_status in {"EXPIRED", "TERMINATED"}:
        new_payment_status, new_status = "expired", "expired"
    elif order_status == "ACTIVE":
        new_payment_status, new_status = "created", "open"
    else:
        new_payment_status, new_status = tx.get("payment_status", "created"), tx.get("status", "open")

    # Fetch payments list for this order to get the Cashfree payment id.
    cashfree_payment_id = None
    try:
        pays_resp = requests.get(f"{_cashfree_base_url()}/pg/orders/{order_id}/payments", headers=headers, timeout=10)
        if pays_resp.status_code == 200:
            payments = pays_resp.json() or []
            for p in payments:
                if p.get("payment_status") == "SUCCESS":
                    cashfree_payment_id = p.get("cf_payment_id") or p.get("bank_reference") or ""
                    break
    except Exception as e:
        logger.warning(f"Cashfree payments fetch failed (non-fatal): {e}")

    update = {"payment_status": new_payment_status, "status": new_status, "updated_at": now_iso()}
    if cashfree_payment_id:
        update["cashfree_payment_id"] = cashfree_payment_id
    await db.payment_transactions.update_one({"session_id": order_id}, {"$set": update})

    if new_payment_status == "paid" and tx.get("payment_status") != "paid" and tx.get("registration_id"):
        await _mark_registration_paid(tx["registration_id"], float(tx.get("amount", 0.0)), cashfree_payment_id or "")

    return {
        "payment_status": new_payment_status,
        "status": new_status,
        "amount": tx.get("amount"),
        "currency": tx.get("currency", "inr"),
    }


@api_router.post("/webhook/cashfree")
async def cashfree_webhook(request: Request):
    """Cashfree → us. Signature = HMAC-SHA256(webhook_secret, timestamp + raw_body).
    Accepts all event types; persists reconciliation for PAYMENT_SUCCESS_WEBHOOK
    and PAYMENT_FAILED_WEBHOOK. Always returns 200 to acknowledge."""
    raw = await request.body()
    signature = request.headers.get("x-webhook-signature", "")
    timestamp = request.headers.get("x-webhook-timestamp", "")
    secret = os.environ.get("CASHFREE_WEBHOOK_SECRET")
    if not secret:
        logger.warning("Cashfree webhook received but CASHFREE_WEBHOOK_SECRET not set; skipping.")
        return {"received": True}
    if not signature or not timestamp:
        logger.warning("Cashfree webhook missing signature/timestamp headers")
        raise HTTPException(status_code=400, detail="Missing signature headers")

    signed_payload = (timestamp + raw.decode("utf-8", errors="replace")).encode("utf-8")
    expected = base64.b64encode(
        _hmac.new(secret.encode("utf-8"), signed_payload, _hashlib.sha256).digest()
    ).decode()
    if not _hmac.compare_digest(expected, signature):
        logger.warning("Cashfree webhook: invalid signature")
        raise HTTPException(status_code=400, detail="Invalid webhook signature")

    import json as _json
    try:
        event = _json.loads(raw.decode("utf-8"))
    except Exception:
        return {"received": True}

    event_type = event.get("type") or event.get("event", "")
    data = event.get("data") or {}
    order = data.get("order") or {}
    payment = data.get("payment") or {}
    order_id = order.get("order_id") or data.get("order_id")
    cashfree_payment_id = payment.get("cf_payment_id") or payment.get("payment_id") or ""
    amount = float(payment.get("payment_amount") or order.get("order_amount") or 0.0)

    if not order_id:
        return {"received": True}

    if event_type in {"PAYMENT_SUCCESS_WEBHOOK", "PAYMENT_USER_DROPPED_WEBHOOK"} and (
        payment.get("payment_status") == "SUCCESS" or event_type == "PAYMENT_SUCCESS_WEBHOOK"
    ):
        tx = await db.payment_transactions.find_one({"session_id": order_id}, {"_id": 0})
        if tx and tx.get("payment_status") != "paid":
            await db.payment_transactions.update_one(
                {"session_id": order_id},
                {"$set": {
                    "payment_status": "paid",
                    "status": "captured",
                    "cashfree_payment_id": cashfree_payment_id,
                    "updated_at": now_iso(),
                }},
            )
            if tx.get("registration_id"):
                await _mark_registration_paid(tx["registration_id"], amount or float(tx.get("amount", 0.0)), cashfree_payment_id)
    elif event_type == "PAYMENT_FAILED_WEBHOOK":
        await db.payment_transactions.update_one(
            {"session_id": order_id},
            {"$set": {"payment_status": "failed", "status": "failed", "updated_at": now_iso()}},
        )
    return {"received": True}

@api_router.get("/")
async def root():
    return {"message": "SCALE India API"}


app.include_router(api_router)

app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)
