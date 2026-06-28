from __future__ import annotations

import asyncio
import io
import logging
import os
import re
import shutil
import uuid
import warnings
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from zoneinfo import ZoneInfo

from telegram import (
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Update,
    WebAppInfo,
)
from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden, RetryAfter, TelegramError
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    PicklePersistence,
    filters,
)
from telegram.warnings import PTBUserWarning

from config import SETTINGS, is_admin
from core.backup_service import (
    backup_metadata,
    create_operational_backup,
    create_payload_backup,
    list_payload_backups,
    load_payload_backup,
    prune_operational_backups,
    upload_external_backup,
    verify_payload_backup,
)
from core.db import load_db, with_db
from core.domain import (
    DISCOUNT_TIERS,
    activate_vip,
    add_points,
    apply_referral,
    assign_discount_from_pool,
    audit,
    card_payment_settings_ready,
    claim_vip_order_approval,
    complete_mission,
    create_reward_request,
    discount_stock_snapshot,
    ensure_discount_system,
    ensure_referral,
    finalize_vip_order_approval,
    find_vip_order,
    is_vip,
    projected_vip_expiry,
    record_event,
    recover_stale_order_claim,
    refill_discount_pool,
    register_user,
    release_discount,
    release_vip_order_approval,
    reserve_discount,
    resolve_registered_user_id,
    return_discount_to_pool,
    stale_vip_order_claims,
    store_vip_order_processing_invite,
    usdt_payment_settings_ready,
    validate_discount,
)
from core.heartbeat import write_heartbeat
from core.observability import (
    configure as configure_observability,
)
from core.observability import (
    increment as metric_increment,
)
from core.observability import (
    observed_job,
    start_health_server,
    stop_health_server,
)
from core.observability import (
    persist as persist_observability,
)
from core.observability import (
    record_error as record_observability_error,
)
from core.process_lock import acquire_single_instance
from core.rate_limit import allow as rate_limit_allow
from core.utils import (
    chunk_text,
    configure_logging,
    display_dt,
    esc,
    parse_dt,
    parse_finite_float,
    parse_positive_int,
    utc_iso,
    utc_now,
)
from modules.admin_access import (
    ALL_PERMISSIONS,
    PERMISSION_ADMIN_MANAGEMENT,
    PERMISSION_ADMIN_SHIFTS,
    PERMISSION_AUDIT_LOGS,
    PERMISSION_AUTOMATIONS,
    PERMISSION_BACKUPS,
    PERMISSION_BROADCAST,
    PERMISSION_CHANNEL_MANAGEMENT,
    PERMISSION_CONTEST_STATS,
    PERMISSION_CONTESTS,
    PERMISSION_CRM,
    PERMISSION_DASHBOARD,
    PERMISSION_DISCOUNTS,
    PERMISSION_EDUCATION,
    PERMISSION_EXPORT_CSV,
    PERMISSION_FAQ,
    PERMISSION_LABELS,
    PERMISSION_LEADERBOARD,
    PERMISSION_MARKET_INTELLIGENCE,
    PERMISSION_MISSIONS,
    PERMISSION_PAID_EDUCATION,
    PERMISSION_PAYMENTS,
    PERMISSION_PORTFOLIO,
    PERMISSION_RENEWALS,
    PERMISSION_REWARD_POINTS,
    PERMISSION_REWARD_REQUESTS,
    PERMISSION_SHORT_LABELS,
    PERMISSION_SIGNAL_DELETE,
    PERMISSION_SIGNAL_EDIT,
    PERMISSION_SIGNAL_RESULTS,
    PERMISSION_SIGNALS,
    PERMISSION_SYSTEM_CONTROL,
    PERMISSION_TICKETS,
    PERMISSION_TWO_STEP_APPROVALS,
    PERMISSION_USER_REWARDS,
    PERMISSION_USERS,
    PERMISSION_VIP_EXTENSION,
    PERMISSION_VIP_SETTINGS,
    delegated_admins,
    get_delegated_admin,
    normalize_admin_id,
    remove_delegated_admin,
    set_permissions,
    toggle_permission,
    upsert_delegated_admin,
)
from modules.admin_access import (
    has_permission as delegated_has_permission,
)
from modules.admin_access import (
    is_any_admin as db_is_any_admin,
)
from modules.admin_control_center import (
    CATEGORIES as CONTROL_CATEGORIES,
)
from modules.admin_control_center import (
    FIELD_BY_KEY as CONTROL_FIELDS,
)
from modules.admin_control_center import (
    MODULE_BY_KEY as CONTROL_MODULES,
)
from modules.admin_control_center import (
    NOTIFICATION_KEYS,
    close_league_season,
    control_summary,
    ensure_control_center,
    export_control_payload,
    feature_for_callback,
    is_module_enabled,
    notification_allowed,
    notification_preferences,
    pause_notifications,
    record_maintenance,
    set_control_value,
    set_notification_quiet_hours,
    set_notification_timezone,
    start_league_season,
    toggle_control_value,
    toggle_notification,
    trim_runtime_data,
)
from modules.admin_control_center import (
    apply_preset as apply_control_preset,
)
from modules.admin_control_center import (
    category_modules as control_category_modules,
)
from modules.admin_control_center import (
    module_state as control_module_state,
)
from modules.admin_control_center import (
    reset_module as reset_control_module,
)
from modules.advanced_features import (
    ALERT_ASSETS,
    ALERT_LOCAL_ASSETS,
    active_ban,
    create_price_alert,
    delete_price_alert,
    find_registered_user,
    price_alert_history,
    random_reward_recipients,
    record_user_reward,
    register_signal_record,
    reset_signal_channel_stats,
    reset_signal_result,
    rewards_for_user,
    set_reward_points,
    set_user_ban,
    signal_channel_stats,
    signal_channel_stats_reset_at,
    toggle_price_alert,
    transactions_csv,
    triggered_price_alerts,
    unban_user,
    update_reward_status,
    user_price_alerts,
    user_segments,
)
from modules.analytics import admin_dashboard_snapshot, user_account_snapshot
from modules.broadcast_queue import (
    broadcast_progress,
    cancel_broadcast,
    claim_broadcast_batch,
    enqueue_broadcast,
    find_broadcast_job,
    pause_broadcast,
    record_batch_results,
    resume_broadcast,
)
from modules.calculator import calculate_position_size
from modules.channel_management import (
    due_scheduled_signals,
    ensure_channel_management,
    get_channel_management,
    live_status_text,
    normalize_invite_link,
    parse_schedule_time,
    schedule_signal,
    scheduled_signal_rows,
    set_channel_option,
    set_force_join,
    signal_age_minutes,
    signal_board_page,
    smart_pin_text,
    update_scheduled_signal,
)
from modules.contest import (
    add_candle_guess,
    add_chart_answer,
    add_price_guess,
    end_candle_contest,
    end_chart_contest,
    end_price_contest,
    get_open_candle_contest,
    get_open_chart_contest,
    get_open_price_contest,
    get_unsettled_price_contest,
    mark_deadline_notification_result,
    refresh_all_contests,
    start_candle_contest,
    start_chart_contest,
    start_price_contest,
)
from modules.crypto_prices import CryptoQuote, fetch_crypto_quote, popular_crypto_assets, search_crypto
from modules.economic_calendar import (
    filter_events as filter_economic_events,
)
from modules.economic_calendar import (
    render_admin_event as render_admin_calendar_event,
)
from modules.economic_calendar import (
    render_public_calendar,
)
from modules.economic_calendar import (
    render_selected_events as render_selected_calendar_events,
)
from modules.education import (
    create_lesson as create_education_lesson,
)
from modules.education import (
    delete_lesson as delete_education_lesson,
)
from modules.education import (
    duplicate_lesson,
    education_statistics,
    lesson_progress,
    mark_lesson_complete,
    rate_lesson,
    set_lesson_status,
    visible_lessons,
)
from modules.education import (
    find_lesson as find_education_lesson,
)
from modules.education import (
    update_lesson as update_education_lesson,
)
from modules.iran_prices import IranMarketQuote, fetch_iran_market_snapshot
from modules.league import get_league, get_level
from modules.management_suite import (
    FINAL_SIGNAL_STATUSES,
    add_crm_note,
    analyst_performance,
    approval_settings,
    approve_education_order,
    automation_settings,
    create_backup,
    create_education_order,
    create_pending_approval,
    crm_summary,
    delete_signal_permanently,
    edit_signal,
    find_education_order,
    has_education_access,
    inactive_automation_events,
    is_admin_on_shift,
    issue_custom_discount,
    load_backup,
    mark_automation_log,
    mark_renewal_event,
    operation_requires_approval,
    pending_approvals,
    renewal_events,
    resolve_pending_approval,
    set_admin_shift,
    set_crm_follow_up,
    set_signal_lifecycle,
    set_signal_metrics,
    signal_status_label,
    toggle_admin_shift,
    toggle_crm_tag,
    tracking_candidates,
    update_automation_setting,
)
from modules.market_data import fetch_ranges
from modules.market_intelligence import (
    api_states,
    build_market_snapshot,
    build_outlooks,
    create_briefing,
    ensure_market_intelligence,
    get_briefing,
    latest_snapshot,
    morning_generation_due,
    render_economy,
    render_energy,
    render_filings,
    render_morning_brief,
    render_news,
    render_outlook,
    render_selected_news,
    save_snapshot,
    scenario_performance,
    set_briefing_status,
    test_api_connections,
)
from modules.market_intelligence import (
    update_settings as update_market_intelligence_settings,
)
from modules.missions import (
    ALLOWED_EVENTS as MISSION_EVENTS,
)
from modules.missions import (
    create_mission as create_managed_mission,
)
from modules.missions import (
    delete_mission as delete_managed_mission,
)
from modules.missions import (
    duplicate_mission,
    find_mission,
    mission_available,
    mission_progress_snapshot,
    toggle_mission,
)
from modules.missions import (
    update_mission as update_managed_mission,
)
from modules.portfolio import (
    add_journal_admin_note,
    clear_watchlist,
    delete_journal_entry,
    ensure_signal_journal_entry,
    journal_csv,
    journal_entries,
    journal_stats,
    portfolio_admin_summary,
    remove_watchlist_symbol,
    set_watchlist_alerts,
    toggle_watchlist_symbol,
    update_journal_result,
    watchlist_for_user,
)
from modules.prices import fetch_price, normalize_market_symbol
from modules.privacy import (
    cancel_account_deletion,
    export_user_json,
    process_due_deletions,
    request_account_deletion,
    retention_cleanup,
)
from modules.sales_growth import (
    active_vip_plans,
    create_public_discount,
    create_vip_plan,
    create_weekly_public_discount,
    crm_segment_snapshot,
    cycle_vip_plan_audience,
    delete_vip_plan,
    ensure_vip_plans,
    expire_public_discount,
    get_vip_plan,
    public_discount_codes,
    sales_funnel_snapshot,
    toggle_public_discount,
    toggle_vip_plan,
    toggle_vip_plan_highlight,
    update_vip_plan,
)
from modules.signal_portal import (
    current_signal_cycle,
    get_user_signal_choice,
    release_reserved_signal_number,
    reserve_signal_identity,
    reset_signal_cycle,
    set_user_signal_choice,
    signal_display_number,
    signal_portal_stats,
    user_signal_status_text,
    user_visible_signals,
)
from modules.signal_reference import find_signal_by_delivery, parse_signal_reply_status, signal_reference
from modules.stock_prices import StockQuote, fetch_stock_quote, popular_stocks, search_stocks
from modules.support import (
    add_internal_note,
    admin_tickets,
    append_ticket_message,
    assign_ticket,
    canned_replies,
    create_canned_reply,
    create_faq,
    create_ticket,
    delete_canned_reply,
    delete_faq,
    find_canned_reply,
    find_faq,
    find_ticket,
    internal_notes,
    record_faq_feedback,
    record_faq_view,
    search_faqs,
    set_ticket_priority,
    set_ticket_satisfaction,
    set_ticket_status,
    ticket_attachment_transport,
    toggle_canned_reply,
    toggle_faq,
    update_faq,
    user_tickets,
)
from modules.user_experience import BOT_GUIDE_TOPICS, search_internal
from modules.user_intelligence import (
    SEGMENT_LABELS,
    build_user_profile,
    full_user_export_zip,
    points_ledger_csv,
    rebuild_all_user_profiles,
    record_user_activity,
    user_activity_csv,
    user_master_csv,
)
from modules.vip import check_expired_vips, restore_vip_channel_access
from ui.button_factory import (
    InlineKeyboardButton,
    _telegram_request_with_button_fallback,
)

logger = logging.getLogger(__name__)
warnings.filterwarnings("ignore", message="If 'per_message=False'.*", category=PTBUserWarning)

(
    BUY_COUPON,
    BUY_RECEIPT,
    CALC_SYMBOL,
    CALC_BALANCE,
    CALC_RISK,
    CALC_ENTRY,
    CALC_SL,
    PRICE_GUESS,
    CANDLE_GUESS,
    SIG_SYMBOL,
    SIG_TYPE,
    SIG_ENTRY,
    SIG_TP,
    SIG_SL,
    SIG_RISK,
    SIG_TARGET,
    VIP_FIELD_VALUE,
    DISC_PERCENT,
    DISC_SEND_UID,
    DISC_SEND_PERCENT,
    LESSON_INPUT,
    PRICE_CONTEST_SYMBOL,
    PRICE_CONTEST_MEDIA,
    PRICE_CONTEST_DURATION,
    PRICE_CONTEST_FINAL,
    CHART_CONTEST_INPUT,
    CHART_CONTEST_FINAL,
    CANDLE_CONTEST_FINAL,
    MISSION_INPUT,
    VIP_EXT_UID,
    VIP_EXT_DAYS,
    CHART_CONTEST_DURATION,
    CANDLE_CONTEST_DURATION,
    MISSION_MANUAL_UID,
    MISSION_MANUAL_ID,
    TICKET_NEW_MESSAGE,
    TICKET_USER_REPLY,
    TICKET_ADMIN_REPLY,
    FAQ_ADD_QUESTION,
    FAQ_ADD_ANSWER,
    CONTEST_REWARD_INPUT,
    PRICE_ALERT_ASSET,
    PRICE_ALERT_CONDITION,
    PRICE_ALERT_VALUE,
    USDT_CONVERT_AMOUNT,
    ADMIN_USER_SEARCH,
    ADMIN_USER_POINTS,
    ADMIN_USER_BAN_REASON,
    BROADCAST_SEGMENT,
    BROADCAST_MESSAGE,
    DISC_RANDOM_PERCENT,
    DISC_RANDOM_COUNT,
    REWARD_POINTS_INPUT,
    SIG_TIMEFRAME,
    SIG_ANALYSIS,
    SIG_VOLATILITY,
    SIG_STRATEGY,
    SIG_CONFIDENCE,
    SIG_NOTES,
    ADMIN_ADD_ID,
    ADMIN_PRIVATE_CHANNEL_DAYS,
    CRM_NOTE_INPUT,
    CRM_TAG_INPUT,
    CRM_FOLLOWUP_INPUT,
    AUTOMATION_SETTING_INPUT,
    ADMIN_SHIFT_INPUT,
    SIGNAL_EDIT_INPUT,
    SIGNAL_METRICS_INPUT,
    EDUCATION_RECEIPT,
) = range(69)

SIG_SCHEDULE_TIME, FORCE_JOIN_LINK_INPUT, CRYPTO_SEARCH_INPUT, STOCK_SEARCH_INPUT = range(69, 73)
ENTERPRISE_CONTROL_INPUT, TICKET_INTERNAL_NOTE_INPUT, TICKET_CANNED_REPLY_INPUT = range(73, 76)
FAQ_EDIT_INPUT, FAQ_SEARCH_INPUT = range(76, 78)
LESSON_EDIT_INPUT = 78
MISSION_EDIT_INPUT = 79
JOURNAL_RESULT_INPUT = 80
INTERNAL_SEARCH_INPUT = 84
VIP_PLAN_INPUT = 85
PUBLIC_DISCOUNT_INPUT = 86
VIP_PLAN_NAME_INPUT = 87
VIP_PLAN_PRICE_INPUT = 88
VIP_PLAN_DAYS_INPUT = 89
VIP_PLAN_AUDIENCE_INPUT = 90
VIP_PLAN_ORIGINAL_INPUT = 91
VIP_PLAN_LIMIT_INPUT = 92
VIP_PLAN_HIGHLIGHT_INPUT = 93
VIP_PLAN_FEATURES_INPUT = 94
VIP_PLAN_DESCRIPTION_INPUT = 95
VIP_PLAN_WINDOW_INPUT = 96
PUBLIC_CODE_INPUT = 97
PUBLIC_PERCENT_INPUT = 98
PUBLIC_WINDOW_INPUT = 99
PUBLIC_MAX_USES_INPUT = 100
PUBLIC_USER_LIMIT_INPUT = 101
VIP_PLAN_EDIT_INPUT = 102
JOURNAL_ADMIN_NOTE_INPUT = 81
PORTFOLIO_USER_INPUT = 82
PORTFOLIO_RESULT_INPUT = 83

SYMBOLS = ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "XAGUSD", "US100", "BTCUSD"]

_RUNTIME_BOT_USERNAME = SETTINGS.bot_username


def _remember_runtime_bot_username(value: str | None) -> str:
    """Store the authenticated Telegram username for links and Mini App routing."""
    global _RUNTIME_BOT_USERNAME
    candidate = str(value or "").strip().lstrip("@")
    if re.fullmatch(r"[A-Za-z0-9_]{5,32}", candidate):
        if SETTINGS.bot_username and SETTINGS.bot_username.lower() != candidate.lower():
            logger.warning(
                "Configured BOT_USERNAME @%s differs from authenticated bot @%s; using authenticated value",
                SETTINGS.bot_username,
                candidate,
            )
        _RUNTIME_BOT_USERNAME = candidate
    return _RUNTIME_BOT_USERNAME


def effective_bot_username() -> str:
    return _RUNTIME_BOT_USERNAME or SETTINGS.bot_username

def back(callback: str) -> list[list[InlineKeyboardButton]]:
    return [[InlineKeyboardButton("↩️ بازگشت", callback_data=callback)]]


def standard_user_nav(
    *,
    previous_callback: str | None = None,
    previous_label: str = "↩️ بازگشت",
    section_callback: str | None = None,
    section_label: str = "🧭 مرکز بخش",
    include_home: bool = True,
) -> list[list[InlineKeyboardButton]]:
    """Consistent navigation footer for all user-facing screens."""
    rows: list[list[InlineKeyboardButton]] = []
    first: list[InlineKeyboardButton] = []
    if previous_callback:
        first.append(InlineKeyboardButton(previous_label, callback_data=previous_callback))
    if section_callback and section_callback != previous_callback:
        first.append(InlineKeyboardButton(section_label, callback_data=section_callback))
    if first:
        rows.append(first)
    if include_home:
        rows.append([InlineKeyboardButton("🏠 منوی اصلی", callback_data="home")])
    return rows


def webapp_row() -> list[InlineKeyboardButton] | None:
    if not SETTINGS.has_webapp:
        return None
    parsed = urlparse(SETTINGS.webapp_url)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    username = effective_bot_username()
    if username:
        query["bot"] = username
    url = urlunparse(parsed._replace(query=urlencode(query)))
    return [InlineKeyboardButton("🌀 ورود به مرکز VordexFX", web_app=WebAppInfo(url=url), style="primary")]


def with_webapp(rows: list[list[InlineKeyboardButton]]) -> list[list[InlineKeyboardButton]]:
    row = webapp_row()
    return ([row] if row else []) + rows


def _is_any_admin(user_id: int | str) -> bool:
    return db_is_any_admin(load_db(), user_id)


def _has_admin_permission(user_id: int | str, permission: str) -> bool:
    db = load_db()
    return delegated_has_permission(db, user_id, permission) and is_admin_on_shift(db, user_id)


def _has_any_admin_permission(user_id: int | str, *permissions: str) -> bool:
    if is_admin(user_id):
        return True
    return any(_has_admin_permission(user_id, permission) for permission in permissions)


def _admin_ids_for_permission(permission: str) -> list[int]:
    db = load_db()
    ids = {
        int(admin_id)
        for admin_id in SETTINGS.admin_ids
        if is_admin_on_shift(db, admin_id)
    }
    for uid, row in delegated_admins(db).items():
        if row.get("active", True) and permission in row.get("permissions", []) and is_admin_on_shift(db, uid):
            ids.add(int(uid))
    return sorted(ids)


def _user_navigation_items() -> dict[str, dict[str, Any]]:
    club_items = [
        ("🏅 امتیاز و لیگ", "u_score"),
        ("✅ مأموریت‌های من", "u_missions"),
        ("🏆 جدول برترین‌ها", "u_leaderboard"),
        ("🎁 فروشگاه جوایز", "u_rewards"),
        ("📦 جایزه‌های من", "u_my_rewards"),
        ("🤝 معرفی دوستان", "u_referral"),
    ]
    return {
        "trade": {
            "title": "مرکز معامله‌گری",
            "subtitle": "سیگنال‌ها، واچ‌لیست و ژورنال در یک مسیر منظم",
            "items": [
                ("📡 سیگنال‌های من", "u_signal_portal"),
                ("📊 برآیند سیگنال‌ها", "user_signal_stats"),
                ("⭐ واچ‌لیست من", "user_watchlist"),
                ("📔 ژورنال من", "user_journal"),
            ],
        },
        "account": {
            "title": "حساب و باشگاه",
            "subtitle": "اشتراک، فعالیت، امتیاز، مأموریت و جوایز",
            "items": [
                ("👤 حساب من", "u_account"),
                ("🏅 امتیاز و لیگ", "u_score"),
                ("✅ مأموریت‌های من", "u_missions"),
                ("🎁 فروشگاه جوایز", "u_rewards"),
                ("📦 جایزه‌های من", "u_my_rewards"),
                ("🤝 معرفی دوستان", "u_referral"),
            ],
        },
        "growth": {
            "title": "خدمات و پشتیبانی",
            "subtitle": "خبرهای مهم، پشتیبانی و پاسخ پرسش‌های رایج",
            "items": [
                ("📘 آموزش کار با ربات", "u_bot_guide"),
                ("🔎 جست‌وجوی داخلی", "u_search"),
                ("🗞 خبرهای مهم امروز", "u_calendar"),
                ("🎧 پشتیبانی", "u_support"),
                ("❓ سوالات متداول", "u_faq"),
                ("🏆 جدول برترین‌ها", "u_leaderboard"),
            ],
        },
        "club": {
            "title": "باشگاه و جوایز",
            "subtitle": "امتیاز، مأموریت، رتبه‌بندی، جوایز و معرفی دوستان",
            "items": club_items,
        },
        # Legacy deep links remain valid.
        "more": {
            "title": "خدمات و پشتیبانی",
            "subtitle": "خبرهای مهم، پشتیبانی و پاسخ پرسش‌های رایج",
            "items": [
                ("📘 آموزش کار با ربات", "u_bot_guide"),
                ("🔎 جست‌وجوی داخلی", "u_search"),
                ("🗞 خبرهای مهم امروز", "u_calendar"),
                ("🎧 پشتیبانی", "u_support"),
                ("❓ سوالات متداول", "u_faq"),
                ("🏆 جدول برترین‌ها", "u_leaderboard"),
            ],
        },
    }


def _user_home_snapshot(user_id: int | str) -> dict[str, Any]:
    db = load_db()
    try:
        account = user_account_snapshot(db, user_id)
    except Exception:
        logger.exception("Could not build user home snapshot")
        account = {}
    try:
        stats = signal_portal_stats(db, user_id, vip=is_vip(db, user_id))
    except Exception:
        logger.exception("Could not build signal home snapshot")
        stats = {}
    return {"account": account, "signals": stats}


def user_home_text(user_id: int | str) -> str:
    snapshot = _user_home_snapshot(user_id)
    account = snapshot["account"]
    signals = snapshot["signals"]
    name = _account_display_name(account) if account else "معامله‌گر"
    vip_label = "VIP فعال" if bool(account.get("vip_active")) else "حساب عادی"
    active_signals = int(signals.get("open", 0) or 0)
    return (
        "<b>VordexFX PRO</b>\n"
        f"سلام <b>{esc(name)}</b>\n\n"
        f"وضعیت اشتراک: <b>{vip_label}</b>\n"
        f"سیگنال باز: <b>{active_signals}</b>\n\n"
        "برای استفاده راحت‌تر، ابزارهای اصلی مستقیم در دسترس هستند و بخش‌های معاملاتی داخل مرکز معامله‌گری گروه‌بندی شده‌اند."
    )


def main_menu(user_id: int | str) -> list[list[InlineKeyboardButton]]:
    vip_active = is_vip(load_db(), user_id)
    vip_label = "🟢 مدیریت اشتراک VIP" if vip_active else "🟢 خرید اشتراک VIP"
    rows = [
        [InlineKeyboardButton(vip_label, callback_data="u_vip", style="success")],
        [
            InlineKeyboardButton("🎓 آموزش", callback_data="u_edu"),
            InlineKeyboardButton("💹 قیمت بازار", callback_data="u_price"),
        ],
        [
            InlineKeyboardButton("🧮 ماشین‌حساب ریسک", callback_data="u_calc"),
            InlineKeyboardButton("🏆 مسابقه‌ها", callback_data="u_contests"),
        ],
        [InlineKeyboardButton("📡 مرکز معامله‌گری", callback_data="nav_user:trade")],
        [
            InlineKeyboardButton("👤 حساب و باشگاه", callback_data="nav_user:account"),
            InlineKeyboardButton("🧭 خدمات و پشتیبانی", callback_data="nav_user:growth"),
        ],
    ]
    if _is_any_admin(user_id):
        rows.append([InlineKeyboardButton("🛠 مرکز مدیریت", callback_data="admin_home")])
    return with_webapp(rows)


def user_category_menu(category: str) -> list[list[InlineKeyboardButton]]:
    section = _user_navigation_items().get(category) or _user_navigation_items()["club"]
    items = [InlineKeyboardButton(label, callback_data=callback) for label, callback in section["items"]]
    rows = [items[index : index + 2] for index in range(0, len(items), 2)]
    rows.append([InlineKeyboardButton("🏠 بازگشت به منوی اصلی", callback_data="home")])
    return rows


def user_category_text(category: str, user_id: int | str) -> str:
    navigation = _user_navigation_items()
    section = navigation.get(category) or navigation["growth"]
    db = load_db()
    snapshot = user_account_snapshot(db, user_id)
    summary = ""
    if category == "trade":
        stats = signal_portal_stats(db, user_id, vip=is_vip(db, user_id))
        watch_count = len(watchlist_for_user(db, user_id))
        journal_count = int(journal_stats(db, user_id).get("total", 0) or 0)
        summary = (
            f"سیگنال باز: <b>{int(stats.get('open', 0) or 0)}</b> | "
            f"واچ‌لیست: <b>{watch_count}</b> | ژورنال: <b>{journal_count}</b>"
        )
    elif category in {"account", "club"}:
        vip_text = "فعال" if bool(snapshot.get("vip_active")) else "غیرفعال"
        summary = f"VIP: <b>{vip_text}</b> | امتیاز: <b>{int(snapshot.get('points', 0) or 0):,}</b>"
    else:
        summary = "برای ادامه، یکی از گزینه‌های زیر را انتخاب کنید."
    return (
        f"منوی اصلی  ›  <b>{section['title']}</b>\n\n"
        f"{section['subtitle']}\n\n"
        f"{summary}\n\n"
        "یک گزینه را انتخاب کنید:"
    )


def _admin_menu_items() -> list[tuple[str, str, str]]:
    return [
        ("📡 ارسال سیگنال", "a_signal", PERMISSION_SIGNALS),
        ("📥 پرداخت‌های معلق", "a_pending", PERMISSION_PAYMENTS),
        ("💳 تنظیمات VIP", "a_vip_settings", PERMISSION_VIP_SETTINGS),
        ("🎟 مدیریت تخفیف", "a_disc", PERMISSION_DISCOUNTS),
        ("📚 مدیریت آموزش", "a_edu", PERMISSION_EDUCATION),
        ("🎯 مسابقه‌ها", "a_contest", PERMISSION_CONTESTS),
        ("✅ مأموریت‌ها", "a_missions", PERMISSION_MISSIONS),
        ("👑 تمدید VIP", "a_vip_ext", PERMISSION_VIP_EXTENSION),
        ("🎁 درخواست جوایز", "a_reward_requests", PERMISSION_REWARD_REQUESTS),
        ("📊 داشبورد", "a_dashboard", PERMISSION_DASHBOARD),
        ("📜 لاگ ادمین", "a_logs", PERMISSION_AUDIT_LOGS),
        ("🏆 لیدربورد", "a_leaderboard", PERMISSION_LEADERBOARD),
        ("🎫 مدیریت تیکت‌ها", "a_tickets", PERMISSION_TICKETS),
        ("❓ مدیریت سوالات", "a_faq", PERMISSION_FAQ),
        ("📊 آمار مسابقه‌ها", "a_contest_stats", PERMISSION_CONTEST_STATS),
        ("📈 نتایج سیگنال", "a_signal_results", PERMISSION_SIGNAL_RESULTS),
        ("✏️ ویرایش سیگنال", "a_signal_edit", PERMISSION_SIGNAL_EDIT),
        ("🗑 حذف سیگنال", "a_signal_delete", PERMISSION_SIGNAL_DELETE),
        ("📺 مدیریت کانال", "a_channel_center", PERMISSION_CHANNEL_MANAGEMENT),
        ("📰 اخبار و اقتصاد", "a_market_intel", PERMISSION_MARKET_INTELLIGENCE),
        ("👥 مدیریت کاربران", "a_users", PERMISSION_USERS),
        ("📣 ارسال همگانی", "a_broadcast", PERMISSION_BROADCAST),
        ("🎁 جوایز کاربران", "a_user_rewards", PERMISSION_USER_REWARDS),
        ("⚙️ امتیاز جوایز", "a_reward_points", PERMISSION_REWARD_POINTS),
        ("🗂 CRM کاربران", "a_crm", PERMISSION_CRM),
        ("📔 ژورنال و واچ‌لیست", "a_portfolio", PERMISSION_PORTFOLIO),
        ("🧭 کنترل کامل ربات", "a_control_center", PERMISSION_SYSTEM_CONTROL),
        ("🤖 اتوماسیون مدیریتی", "a_automations", PERMISSION_AUTOMATIONS),
        ("♻️ تمدید هوشمند", "a_renewals", PERMISSION_RENEWALS),
        ("🕒 شیفت ادمین‌ها", "a_shifts", PERMISSION_ADMIN_SHIFTS),
        ("💾 بکاپ و بازیابی", "a_backups", PERMISSION_BACKUPS),
        ("🎓 پرداخت آموزش", "a_edu_orders", PERMISSION_PAID_EDUCATION),
        ("👮 مدیریت ادمین‌ها", "a_admins", PERMISSION_ADMIN_MANAGEMENT),
        ("📦 خروجی اطلاعات", "a_export_csv", PERMISSION_EXPORT_CSV),
    ]


def _admin_navigation_categories() -> dict[str, dict[str, Any]]:
    return {
        "trading": {
            "title": "📡 سیگنال و کانال",
            "subtitle": "ساخت، انتشار، پیگیری نتیجه و مدیریت چرخه سیگنال‌ها",
            "callbacks": ["a_signal", "a_signal_results", "a_signal_edit", "a_signal_delete", "a_channel_center"],
        },
        "content": {
            "title": "📰 محتوا و تعامل",
            "subtitle": "اخبار، آموزش، مسابقه، مأموریت و ارتباط با کاربران",
            "callbacks": ["a_market_intel", "a_edu", "a_contest", "a_missions", "a_faq", "a_broadcast"],
        },
        "sales": {
            "title": "💳 فروش و اشتراک",
            "subtitle": "پرداخت‌ها، VIP، تخفیف، تمدید و سفارش‌های آموزشی",
            "callbacks": ["a_pending", "a_vip_settings", "a_disc", "a_vip_ext", "a_renewals", "a_edu_orders"],
        },
        "users": {
            "title": "👥 کاربران و CRM",
            "subtitle": "پرونده کاربران، پشتیبانی، جوایز و ارتباط مشتریان",
            "callbacks": ["a_users", "a_crm", "a_portfolio", "a_tickets", "a_reward_requests", "a_user_rewards", "a_reward_points"],
        },
        "analytics": {
            "title": "📊 آمار و گزارش‌ها",
            "subtitle": "داشبورد، عملکرد، لاگ‌ها و خروجی اطلاعات",
            "callbacks": ["a_dashboard", "a_logs", "a_leaderboard", "a_contest_stats", "a_export_csv"],
        },
        "system": {
            "title": "⚙️ سیستم و امنیت",
            "subtitle": "مرکز کنترل جامع، اتوماسیون، شیفت‌ها، بکاپ و مدیران",
            "callbacks": ["a_control_center", "a_automations", "a_shifts", "a_backups", "a_admins"],
        },
    }


def _admin_granted_permissions(user_id: int | str) -> set[str]:
    if is_admin(user_id):
        return set(ALL_PERMISSIONS)
    row = get_delegated_admin(load_db(), user_id) or {}
    return set(row.get("permissions", [])) if row.get("active", True) else set()


def _admin_items_by_callback() -> dict[str, tuple[str, str, str]]:
    return {callback: (label, callback, permission) for label, callback, permission in _admin_menu_items()}


def _admin_category_available(category: str, granted: set[str]) -> bool:
    section = _admin_navigation_categories().get(category, {})
    item_map = _admin_items_by_callback()
    return any(item_map[callback][2] in granted for callback in section.get("callbacks", []) if callback in item_map)


def _admin_counts() -> dict[str, int]:
    db = load_db()
    current_cycle = int(current_signal_cycle(db).get("current_id", 1) or 1)
    active_signals = sum(
        1
        for row in db.get("signals", [])
        if isinstance(row, dict)
        and int(row.get("cycle_id", current_cycle) or current_cycle) == current_cycle
        and str(row.get("status") or "open") not in FINAL_SIGNAL_STATUSES
    )
    pending_payments = sum(
        1 for row in db.get("vip_orders", [])
        if isinstance(row, dict) and row.get("status") in {"pending", "approving"}
    )
    pending_education = sum(
        1 for row in db.get("education_orders", [])
        if isinstance(row, dict) and row.get("status") in {"pending", "approving"}
    )
    open_tickets = sum(
        1 for row in db.get("tickets", [])
        if isinstance(row, dict) and row.get("status") == "open"
    )
    pending_rewards = sum(
        1 for row in db.get("reward_requests", [])
        if isinstance(row, dict) and row.get("status") in {"pending", "requested"}
    )
    scheduled = sum(
        1 for row in db.get("scheduled_signals", [])
        if isinstance(row, dict) and row.get("status") in {"pending", "retry"}
    )
    return {
        "trading": active_signals + scheduled,
        "content": 0,
        "sales": pending_payments + pending_education,
        "users": open_tickets + pending_rewards,
        "analytics": 0,
        "system": 0,
        "active_signals": active_signals,
        "scheduled": scheduled,
        "pending_payments": pending_payments,
        "open_tickets": open_tickets,
        "users_total": len(db.get("users", {})),
    }


def admin_home_text(user_id: int | str) -> str:
    counts = _admin_counts()
    role = "مدیر اصلی" if is_admin(user_id) else "مدیر محدود"
    return (
        "🛠 <b>VordexFX Command Center</b>\n"
        f"سطح دسترسی: <b>{role}</b>\n\n"
        f"📡 سیگنال باز: <b>{counts['active_signals']}</b>  •  🕒 زمان‌بندی: <b>{counts['scheduled']}</b>\n"
        f"💳 پرداخت معلق: <b>{counts['pending_payments']}</b>  •  🎫 تیکت باز: <b>{counts['open_tickets']}</b>\n"
        f"👥 کاربران: <b>{counts['users_total']:,}</b>\n\n"
        "مرکز موردنظر را انتخاب کنید:"
    )


def admin_menu(user_id: int | str) -> list[list[InlineKeyboardButton]]:
    granted = _admin_granted_permissions(user_id)
    counts = _admin_counts()
    rows: list[list[InlineKeyboardButton]] = []
    quick: list[InlineKeyboardButton] = []
    if PERMISSION_SIGNALS in granted:
        quick.append(InlineKeyboardButton("⚡ ارسال سیگنال", callback_data="a_signal"))
    if PERMISSION_DASHBOARD in granted:
        quick.append(InlineKeyboardButton("📊 داشبورد", callback_data="a_dashboard"))
    if quick:
        rows.append(quick)
    category_buttons: list[InlineKeyboardButton] = []
    for key, section in _admin_navigation_categories().items():
        if not _admin_category_available(key, granted):
            continue
        count = counts.get(key, 0)
        suffix = f" · {count}" if count else ""
        category_buttons.append(
            InlineKeyboardButton(f"{section['title']}{suffix}", callback_data=f"admin_cat:{key}")
        )
    rows.extend(category_buttons[index : index + 2] for index in range(0, len(category_buttons), 2))
    rows.append(
        [
            InlineKeyboardButton("🔄 تازه‌سازی", callback_data="admin_home"),
            InlineKeyboardButton("🏠 منوی کاربر", callback_data="home"),
        ]
    )
    return rows


def admin_category_menu(category: str, user_id: int | str) -> list[list[InlineKeyboardButton]]:
    granted = _admin_granted_permissions(user_id)
    section = _admin_navigation_categories().get(category)
    if not section:
        return [[InlineKeyboardButton("↩️ مرکز مدیریت", callback_data="admin_home")]]
    item_map = _admin_items_by_callback()
    buttons: list[InlineKeyboardButton] = []
    for callback in section["callbacks"]:
        item = item_map.get(callback)
        if not item or item[2] not in granted:
            continue
        buttons.append(InlineKeyboardButton(item[0], callback_data=item[1]))
    if category == "trading" and PERMISSION_SIGNALS in granted:
        buttons.append(InlineKeyboardButton("🔁 شروع دوره جدید", callback_data="a_signal_cycle"))
    rows = [buttons[index : index + 2] for index in range(0, len(buttons), 2)]
    rows.append(
        [
            InlineKeyboardButton("🔄 تازه‌سازی", callback_data=f"admin_cat:{category}"),
            InlineKeyboardButton("↩️ مرکز مدیریت", callback_data="admin_home"),
        ]
    )
    return rows


def admin_category_text(category: str) -> str:
    section = _admin_navigation_categories().get(category)
    if not section:
        return "🛠 <b>مرکز مدیریت</b>"
    counts = _admin_counts()
    extra = ""
    if category == "trading":
        extra = f"\n\n📡 باز: <b>{counts['active_signals']}</b>  •  زمان‌بندی: <b>{counts['scheduled']}</b>"
    elif category == "sales":
        extra = f"\n\n💳 پرداخت معلق: <b>{counts['pending_payments']}</b>"
    elif category == "users":
        extra = f"\n\n🎫 تیکت باز: <b>{counts['open_tickets']}</b>"
    elif category == "system":
        summary = control_summary(load_db())
        extra = f"\n\n🧭 ماژول فعال: <b>{summary['enabled_modules']}/{summary['modules']}</b>"
    return (
        f"🛠 مرکز مدیریت  ›  <b>{section['title']}</b>\n\n"
        f"{section['subtitle']}"
        f"{extra}\n\n"
        "عملیات موردنظر را انتخاب کنید:"
    )



def _control_value_text(value: Any) -> str:
    if isinstance(value, bool):
        return "روشن ✅" if value else "خاموش ⛔️"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def _control_center_rows(db: dict[str, Any]) -> list[list[InlineKeyboardButton]]:
    rows: list[list[InlineKeyboardButton]] = []
    buttons: list[InlineKeyboardButton] = []
    for key, (title, _) in CONTROL_CATEGORIES.items():
        modules = control_category_modules(key)
        enabled = sum(1 for item in modules if is_module_enabled(db, item.key))
        buttons.append(InlineKeyboardButton(f"{title} ({enabled}/{len(modules)})", callback_data=f"ecc_cat:{key}"))
    rows.extend(buttons[index:index + 2] for index in range(0, len(buttons), 2))
    rows.extend([
        [
            InlineKeyboardButton("✅ فعال‌سازی کامل", callback_data="ecc_preset:full"),
            InlineKeyboardButton("🛡 حالت امن", callback_data="ecc_preset:safe"),
        ],
        [
            InlineKeyboardButton("♻️ تنظیمات پیش‌فرض", callback_data="ecc_preset:default"),
            InlineKeyboardButton("🩺 عیب‌یابی زنده", callback_data="ecc_diag"),
        ],
        [
            InlineKeyboardButton("🧹 نگهداری سیستم", callback_data="ecc_maintenance"),
            InlineKeyboardButton("📦 خروجی تنظیمات", callback_data="ecc_export"),
        ],
        [InlineKeyboardButton("↩️ مرکز مدیریت", callback_data="admin_home")],
    ])
    return rows


async def a_control_center(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SYSTEM_CONTROL):
        return
    query = update.callback_query
    await query.answer()
    db = load_db()
    summary = control_summary(db)
    root = ensure_control_center(db)
    text = (
        "🧭 <b>مرکز کنترل جامع VordexFX</b>\n\n"
        "تمام قابلیت‌های عملیاتی ربات از این بخش قابل روشن/خاموش‌کردن و تنظیم هستند. "
        "تغییرات بدون نیاز به ویرایش فایل و پس از ثبت، بلافاصله در دیتابیس اعمال می‌شوند.\n\n"
        f"ماژول‌ها: <b>{summary['modules']}</b>\n"
        f"فعال: <b>{summary['enabled_modules']}</b> | غیرفعال: <b>{summary['disabled_modules']}</b>\n"
        f"کنترل‌های روشن/خاموش: <b>{summary['active_controls']}/{summary['boolean_controls']}</b>\n"
        f"آخرین تغییر: <code>{esc(root.get('last_updated_at') or '-')}</code>"
    )
    await edit(query, text, _control_center_rows(db))


async def control_category_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SYSTEM_CONTROL):
        return
    query = update.callback_query
    await query.answer()
    category = str(query.data or "").split(":", 1)[1]
    if category not in CONTROL_CATEGORIES:
        await query.answer("دسته پیدا نشد", show_alert=True)
        return
    db = load_db()
    title, subtitle = CONTROL_CATEGORIES[category]
    rows: list[list[InlineKeyboardButton]] = []
    lines = [f"🧭 مرکز کنترل  ›  <b>{title}</b>", "", subtitle, ""]
    for module in control_category_modules(category):
        enabled = is_module_enabled(db, module.key)
        icon = "✅" if enabled else "⛔️"
        lines.append(f"{icon} <b>{module.label}</b> — {esc(module.description)}")
        rows.append([InlineKeyboardButton(f"{icon} {module.label}", callback_data=f"ecc_mod:{module.key}")])
    rows.append([InlineKeyboardButton("↩️ مرکز کنترل", callback_data="a_control_center")])
    await edit(query, "\n".join(lines), rows)


CONTROL_OPERATION_LINKS: dict[str, tuple[str, str]] = {
    "edu": ("📚 مدیریت محتوای آموزش", "a_edu"),
    "missions": ("✅ مدیریت مأموریت‌ها", "a_missions"),
    "faq": ("❓ مدیریت سوالات", "a_faq"),
    "support": ("🎫 صندوق تیکت‌ها", "a_tickets"),
    "portal": ("📊 مدیریت پرتال سیگنال", "a_signal_results"),
    "watchlists": ("⭐ مدیریت واچ‌لیست‌ها", "a_portfolio"),
    "journal": ("📔 مدیریت ژورنال‌ها", "a_portfolio"),
    "signals": ("📡 مدیریت سیگنال‌ها", "a_signal_results"),
    "tracker": ("🛰 مدیریت کانال و ردیاب", "a_channel_center"),
    "channels": ("📺 مدیریت کانال", "a_channel_center"),
    "prices": ("💹 مدیریت اطلاعات بازار", "a_market_intel"),
    "crypto": ("🪙 مدیریت اطلاعات بازار", "a_market_intel"),
    "stocks": ("📈 مدیریت اطلاعات بازار", "a_market_intel"),
    "energy": ("🛢 مدیریت اطلاعات بازار", "a_market_intel"),
    "calendar": ("🗓 مدیریت تقویم و اخبار", "a_market_intel"),
    "news": ("📰 مدیریت اخبار و سناریو", "a_market_intel"),
    "league": ("🏆 مشاهده لیدربورد", "a_leaderboard"),
    "contests": ("🎯 مدیریت مسابقات", "a_contest"),
    "rewards": ("🎁 مدیریت جوایز", "a_user_rewards"),
    "referrals": ("👥 مدیریت کاربران", "a_users"),
    "account": ("👤 پرونده کاربران", "a_users"),
    "privacy": ("🔒 پرونده کاربران", "a_users"),
    "dashboard": ("📊 داشبورد واقعی", "a_dashboard"),
    "crm": ("🗂 مرکز CRM", "a_crm"),
    "broadcast": ("📣 ارسال همگانی", "a_broadcast"),
    "admins": ("👮 مدیریت ادمین‌ها", "a_admins"),
    "shifts": ("🕒 مدیریت شیفت‌ها", "a_shifts"),
    "automation": ("🤖 اتوماسیون مدیریتی", "a_automations"),
    "exports": ("📦 خروجی اطلاعات", "a_export_csv"),
    "audit": ("📜 مشاهده لاگ‌ها", "a_logs"),
    "health": ("🩺 اجرای عیب‌یابی", "ecc_diag"),
    "backup": ("💾 بکاپ و بازیابی", "a_backups"),
    "database": ("🧹 نگهداری دیتابیس", "ecc_maintenance"),
    "monitoring": ("🩺 مشاهده سلامت", "ecc_diag"),
    "security": ("👮 مدیریت دسترسی‌ها", "a_admins"),
    "runtime": ("🧹 نگهداری Runtime", "ecc_maintenance"),
}


def _control_module_rows(module_key: str, db: dict[str, Any]) -> list[list[InlineKeyboardButton]]:
    module = CONTROL_MODULES[module_key]
    state = control_module_state(db, module_key)
    rows: list[list[InlineKeyboardButton]] = []
    for field in module.fields:
        value = state.get(field.key, field.default)
        if field.kind == "bool":
            icon = "✅" if bool(value) else "⛔️"
            rows.append([InlineKeyboardButton(f"{icon} {field.label}", callback_data=f"ecc_bool:{module_key}:{field.key}")])
        else:
            rows.append([InlineKeyboardButton(f"✏️ {field.label}: {_control_value_text(value)[:24]}", callback_data=f"ecc_edit:{module_key}:{field.key}")])
    if module_key == "league":
        rows.append([
            InlineKeyboardButton("▶️ شروع فصل", callback_data="ecc_league:start"),
            InlineKeyboardButton("⏹ پایان فصل", callback_data="ecc_league:close"),
        ])
    operation = CONTROL_OPERATION_LINKS.get(module_key)
    if operation:
        rows.append([InlineKeyboardButton(operation[0], callback_data=operation[1])])
    rows.extend([
        [InlineKeyboardButton("♻️ بازنشانی این ماژول", callback_data=f"ecc_reset:{module_key}")],
        [InlineKeyboardButton("↩️ بازگشت دسته", callback_data=f"ecc_cat:{module.category}")],
    ])
    return rows


def _control_module_text(module_key: str, db: dict[str, Any]) -> str:
    module = CONTROL_MODULES[module_key]
    state = control_module_state(db, module_key)
    lines = [f"🧭 <b>{module.label}</b>", "", esc(module.description), ""]
    for field in module.fields:
        value = state.get(field.key, field.default)
        lines.append(f"• {esc(field.label)}: <b>{esc(_control_value_text(value))}</b>")
    if module_key == "league":
        seasons = db.get("league_seasons", [])
        active = next((row for row in reversed(seasons) if row.get("status") == "active"), None)
        lines.extend(["", f"فصل فعال: <b>{esc(active.get('title')) if active else 'ندارد'}</b>"])
        if active:
            lines.append(f"پایان فصل: <code>{esc(active.get('ends_at'))}</code>")
    lines.extend(["", "برای تغییر، یکی از گزینه‌ها را انتخاب کنید."])
    return "\n".join(lines)[:3900]


async def control_module_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SYSTEM_CONTROL):
        return
    query = update.callback_query
    await query.answer()
    module_key = str(query.data or "").split(":", 1)[1]
    if module_key not in CONTROL_MODULES:
        await query.answer("ماژول پیدا نشد", show_alert=True)
        return
    db = load_db()
    await edit(query, _control_module_text(module_key, db), _control_module_rows(module_key, db))


async def control_boolean_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SYSTEM_CONTROL):
        return
    query = update.callback_query
    _, module_key, field_key = str(query.data or "").split(":", 2)
    try:
        value = with_db(lambda db: toggle_control_value(db, module_key, field_key, query.from_user.id))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    with_db(lambda db: audit(db, query.from_user.id, "system_control_toggle", f"{module_key}.{field_key}={value}"))
    await query.answer("روشن شد ✅" if value else "خاموش شد ⛔️", show_alert=False)
    db = load_db()
    await edit(query, _control_module_text(module_key, db), _control_module_rows(module_key, db))


async def control_edit_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SYSTEM_CONTROL):
        return ConversationHandler.END
    query = update.callback_query
    _, module_key, field_key = str(query.data or "").split(":", 2)
    field = CONTROL_FIELDS.get(module_key, {}).get(field_key)
    if not field or field.kind == "bool":
        await query.answer("تنظیم نامعتبر است", show_alert=True)
        return ConversationHandler.END
    await query.answer()
    context.user_data["enterprise_control_edit"] = (module_key, field_key)
    details = []
    if field.minimum is not None:
        details.append(f"حداقل: {field.minimum:g}")
    if field.maximum is not None:
        details.append(f"حداکثر: {field.maximum:g}")
    if field.choices:
        details.append("گزینه‌ها: " + "، ".join(field.choices))
    hint = " | ".join(details)
    await edit(
        query,
        f"✏️ <b>{esc(field.label)}</b>\n\nمقدار جدید را ارسال کنید.\n{esc(hint)}",
        back(f"ecc_mod:{module_key}"),
    )
    return ENTERPRISE_CONTROL_INPUT


async def control_edit_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SYSTEM_CONTROL):
        return ConversationHandler.END
    target = context.user_data.pop("enterprise_control_edit", None)
    if not target:
        await reply(update, "❌ فرایند تغییر تنظیم منقضی شده است.", back("a_control_center"))
        return ConversationHandler.END
    module_key, field_key = target
    raw = update.effective_message.text or ""
    try:
        old, new = with_db(lambda db: set_control_value(db, module_key, field_key, raw, update.effective_user.id))
    except ValueError as exc:
        context.user_data["enterprise_control_edit"] = target
        await reply(update, f"❌ {esc(exc)}\nمقدار صحیح را دوباره ارسال کنید.", back(f"ecc_mod:{module_key}"))
        return ENTERPRISE_CONTROL_INPUT
    with_db(lambda db: audit(db, update.effective_user.id, "system_control_value", f"{module_key}.{field_key}:{old}->{new}"))
    field = CONTROL_FIELDS[module_key][field_key]
    await reply(
        update,
        f"✅ <b>{esc(field.label)}</b> تغییر کرد.\nمقدار جدید: <code>{esc(_control_value_text(new))}</code>",
        [[InlineKeyboardButton("بازگشت به ماژول", callback_data=f"ecc_mod:{module_key}")]],
    )
    return ConversationHandler.END


async def control_reset_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SYSTEM_CONTROL):
        return
    query = update.callback_query
    module_key = str(query.data or "").split(":", 1)[1]
    try:
        with_db(lambda db: reset_control_module(db, module_key, query.from_user.id))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    with_db(lambda db: audit(db, query.from_user.id, "system_control_reset", module_key))
    await query.answer("ماژول به پیش‌فرض بازگشت", show_alert=True)
    db = load_db()
    await edit(query, _control_module_text(module_key, db), _control_module_rows(module_key, db))


async def control_preset_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SYSTEM_CONTROL):
        return
    query = update.callback_query
    preset = str(query.data or "").split(":", 1)[1]
    try:
        with_db(lambda db: apply_control_preset(db, preset, query.from_user.id))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    labels = {"full": "فعال‌سازی کامل", "safe": "حالت امن", "default": "پیش‌فرض"}
    with_db(lambda db: audit(db, query.from_user.id, "system_control_preset", preset))
    await query.answer(f"Preset {labels.get(preset, preset)} اعمال شد", show_alert=True)
    await a_control_center(update, context)


async def control_export_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SYSTEM_CONTROL):
        return
    query = update.callback_query
    await query.answer("در حال ساخت خروجی…")
    payload = export_control_payload(load_db())
    file_obj = io.BytesIO(payload)
    file_obj.name = "vordex-enterprise-control.json"
    await query.message.reply_document(file_obj, caption="📦 خروجی کامل مرکز کنترل ربات")
    with_db(lambda db: audit(db, query.from_user.id, "system_control_export", str(len(payload))))


async def control_diagnostics_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SYSTEM_CONTROL):
        return
    query = update.callback_query
    await query.answer("در حال بررسی سرویس‌ها…")
    checks: list[tuple[str, bool, str]] = []
    try:
        me = await context.bot.get_me()
        checks.append(("Telegram API", bool(me.id), f"@{me.username or '-'}"))
    except TelegramError as exc:
        checks.append(("Telegram API", False, str(exc)[:80]))
    try:
        probe = utc_iso()
        with_db(lambda db: db.setdefault("operations", {}).setdefault("health_probe", {}).update({"at": probe, "admin": str(query.from_user.id)}))
        db = load_db()
        checks.append(("دیتابیس خواندن/نوشتن", db.get("operations", {}).get("health_probe", {}).get("at") == probe, SETTINGS.db_file.name))
    except Exception as exc:
        checks.append(("دیتابیس خواندن/نوشتن", False, str(exc)[:80]))
    for label, channel_id in (("کانال عمومی", SETTINGS.public_channel_id), ("کانال خصوصی", SETTINGS.private_channel_id)):
        if not channel_id:
            checks.append((label, False, "تنظیم نشده"))
            continue
        try:
            chat = await context.bot.get_chat(channel_id)
            checks.append((label, True, str(chat.title or channel_id)[:50]))
        except TelegramError as exc:
            checks.append((label, False, str(exc)[:80]))
    try:
        usage = shutil.disk_usage(SETTINGS.db_file.parent)
        used_pct = round((usage.used / max(1, usage.total)) * 100, 1)
        threshold = int(control_module_state(load_db(), "health").get("disk_warn_pct", 85) or 85)
        checks.append(("فضای دیسک", used_pct < threshold, f"{used_pct}% مصرف"))
    except OSError as exc:
        checks.append(("فضای دیسک", False, str(exc)[:80]))
    backups = [p for p in SETTINGS.backup_dir.glob("*") if p.is_file() and not p.name.endswith(".meta.json")]
    checks.append(("بکاپ", bool(backups), f"{len(backups)} فایل"))
    db = load_db()
    jobs = db.get("operations", {}).get("job_status", {})
    failed_jobs = sum(1 for item in jobs.values() if isinstance(item, dict) and item.get("status") == "error")
    checks.append(("Job Queue", failed_jobs == 0, f"{failed_jobs} خطادار"))
    ok_count = sum(1 for _, ok, _ in checks if ok)
    lines = ["🩺 <b>عیب‌یابی زنده ربات</b>", "", f"موفق: <b>{ok_count}/{len(checks)}</b>", ""]
    for label, ok, detail in checks:
        lines.append(f"{'✅' if ok else '❌'} <b>{esc(label)}</b> — {esc(detail)}")
    with_db(lambda database: record_maintenance(database, query.from_user.id, "diagnostics", {"ok": ok_count, "total": len(checks)}))
    await edit(query, "\n".join(lines), [[InlineKeyboardButton("🔄 بررسی مجدد", callback_data="ecc_diag")], [InlineKeyboardButton("↩️ مرکز کنترل", callback_data="a_control_center")]])


async def control_maintenance_panel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SYSTEM_CONTROL):
        return
    query = update.callback_query
    await query.answer()
    db = load_db()
    text = (
        "🧹 <b>نگهداری سیستم</b>\n\n"
        f"کاربران: <b>{len(db.get('users', {})):,}</b>\n"
        f"فعالیت‌ها: <b>{len(db.get('user_activity', [])):,}</b>\n"
        f"لاگ مدیران: <b>{len(db.get('admin_logs', [])):,}</b>\n"
        f"آرشیو سیگنال: <b>{len(db.get('signal_archive', [])):,}</b>\n\n"
        "عملیات نگهداری فقط داده‌های موقت و قابل بازسازی را محدود می‌کند و رکورد مالی را حذف نمی‌کند."
    )
    rows = [
        [InlineKeyboardButton("🧹 پاک‌سازی داده موقت", callback_data="ecc_maint:trim")],
        [InlineKeyboardButton("👥 بازسازی پروفایل کاربران", callback_data="ecc_maint:profiles")],
        [InlineKeyboardButton("💾 حذف بکاپ‌های اضافی", callback_data="ecc_maint:backups")],
        [InlineKeyboardButton("↩️ مرکز کنترل", callback_data="a_control_center")],
    ]
    await edit(query, text, rows)


async def control_maintenance_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SYSTEM_CONTROL):
        return
    query = update.callback_query
    action = str(query.data or "").split(":", 1)[1]
    await query.answer("در حال اجرا…")
    if action == "trim":
        result = with_db(trim_runtime_data)
        detail = "، ".join(f"{key}: {value}" for key, value in result.items())
    elif action == "profiles":
        profiles = with_db(rebuild_all_user_profiles)
        result = {"profiles": len(profiles)}
        detail = f"{len(profiles):,} پروفایل بازسازی شد"
    elif action == "backups":
        keep = int(control_module_state(load_db(), "backup").get("keep_daily", 14) or 14)
        removed = prune_operational_backups(SETTINGS.backup_dir, keep=max(1, keep))
        result = {"removed": removed, "keep": keep}
        detail = f"{removed} بکاپ اضافی حذف شد"
    else:
        await query.answer("عملیات نامعتبر است", show_alert=True)
        return
    with_db(lambda db: (record_maintenance(db, query.from_user.id, action, result), audit(db, query.from_user.id, "system_maintenance", f"{action}:{result}")))
    await edit(query, f"✅ عملیات انجام شد.\n\n{esc(detail)}", [[InlineKeyboardButton("↩️ نگهداری", callback_data="ecc_maintenance")]])


async def control_league_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SYSTEM_CONTROL):
        return
    query = update.callback_query
    action = str(query.data or "").split(":", 1)[1]
    try:
        if action == "start":
            season = with_db(lambda db: start_league_season(db, query.from_user.id))
            message = f"فصل «{season['title']}» شروع شد"
        elif action == "close":
            season = with_db(lambda db: close_league_season(db, query.from_user.id))
            message = f"فصل «{season['title']}» بسته شد"
        else:
            raise ValueError("عملیات نامعتبر است")
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    with_db(lambda db: audit(db, query.from_user.id, "league_season", f"{action}:{season['id']}"))
    await query.answer(message, show_alert=True)
    db = load_db()
    await edit(query, _control_module_text("league", db), _control_module_rows("league", db))


async def require_admin(
    update: Update,
    permission: str | None = None,
    *,
    allow_limited: bool = False,
) -> bool:
    user = update.effective_user
    allowed = False
    if user:
        if is_admin(user.id):
            allowed = True
        elif permission:
            allowed = _has_admin_permission(user.id, permission)
        elif allow_limited:
            allowed = _is_any_admin(user.id)
    if allowed:
        return True
    if update.callback_query:
        await update.callback_query.answer("❌ شما به این بخش دسترسی ندارید.", show_alert=True)
    elif update.effective_message:
        await update.effective_message.reply_text("❌ شما به این بخش دسترسی ندارید.")
    return False


async def edit(query, text: str, rows: list[list[InlineKeyboardButton]] | None = None) -> None:
    try:
        await _telegram_request_with_button_fallback(
            query.edit_message_text,
            text=text,
            reply_markup=InlineKeyboardMarkup(rows) if rows else None,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
    except BadRequest as exc:
        if "Message is not modified" not in str(exc):
            logger.warning("Could not edit Telegram message: %s", exc)
    except TelegramError:
        logger.exception("Could not edit Telegram message")


async def reply(update: Update, text: str, rows: list[list[InlineKeyboardButton]] | None = None) -> None:
    await _telegram_request_with_button_fallback(
        update.effective_message.reply_text,
        text=text,
        reply_markup=InlineKeyboardMarkup(rows) if rows else None,
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


async def mark_callback_message(query, suffix: str) -> None:
    """Update either a text message or a photo caption after an admin action."""
    try:
        if query.message.photo:
            base = query.message.caption_html or esc(query.message.caption or "")
            await query.edit_message_caption(caption=base + suffix, parse_mode=ParseMode.HTML, reply_markup=None)
        else:
            base = query.message.text_html or esc(query.message.text or "")
            await query.edit_message_text(text=base + suffix, parse_mode=ParseMode.HTML, reply_markup=None)
    except BadRequest as exc:
        if "Message is not modified" not in str(exc):
            logger.warning("Could not mark callback message: %s", exc)
    except TelegramError:
        logger.exception("Could not mark callback message")


def register_current_user(update: Update) -> None:
    if not update.effective_user:
        return
    with_db(lambda db: register_user(db, update.effective_user))


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user:
        return

    def mutate(db: dict) -> tuple[bool, int | None]:
        was_new = str(user.id) not in db.setdefault("users", {})
        register_user(db, user)
        inviter: int | None = None
        if was_new and context.args:
            ok, _, inviter = apply_referral(db, user.id, context.args[0])
            if not ok:
                inviter = None
        return was_new, inviter

    _, inviter = with_db(mutate)
    if inviter:
        try:
            await _telegram_request_with_button_fallback(context.bot.send_message, inviter, "🎉 یک کاربر جدید با لینک معرف شما وارد ربات شد.")
        except TelegramError:
            logger.info("Could not notify referrer %s", inviter)

    if not _is_any_admin(user.id) and not await _user_has_required_membership(context, user.id):
        text, rows = _force_join_prompt()
        await reply(update, text, rows)
        return

    destination = context.args[0].lower() if context.args else ""
    web_destinations = {
        "web_calc": ("برای شروع ماشین‌حساب روی دکمه زیر بزنید.", "u_calc", "شروع ماشین‌حساب"),
        "web_vip": ("برای مشاهده وضعیت و گزینه‌های VIP روی دکمه زیر بزنید.", "u_vip", "مشاهده VIP"),
        "web_edu": ("برای ورود به کتابخانه آموزشی روی دکمه زیر بزنید.", "u_edu", "ورود به آموزش"),
        "web_contests": ("برای مشاهده مسابقات روی دکمه زیر بزنید.", "u_contests", "مشاهده مسابقات"),
        "web_signals": ("برای ورود به مرکز معامله‌گری روی دکمه زیر بزنید.", "nav_user:trade", "ورود به مرکز معامله‌گری"),
        "web_trade": ("سیگنال‌ها، واچ‌لیست و ژورنال در مرکز معامله‌گری قرار دارند.", "nav_user:trade", "ورود به مرکز معامله‌گری"),
        "web_watchlist": ("برای ورود به واچ‌لیست روی دکمه زیر بزنید.", "user_watchlist", "مشاهده واچ‌لیست"),
        "web_journal": ("برای ورود به ژورنال معاملاتی روی دکمه زیر بزنید.", "user_journal", "مشاهده ژورنال"),
        "web_account_hub": ("حساب، امتیاز، مأموریت‌ها و جوایز در این بخش قرار دارند.", "nav_user:account", "ورود به حساب و باشگاه"),
        "web_services": ("اخبار مهم، پشتیبانی و سوالات متداول در این بخش قرار دارند.", "nav_user:growth", "ورود به خدمات و پشتیبانی"),
        "web_prices": ("برای مشاهده بازار زنده روی دکمه زیر بزنید.", "u_price", "مشاهده قیمت‌ها"),
        "web_news": ("برای مشاهده خبرهای مهم امروز روی دکمه زیر بزنید.", "u_calendar", "مشاهده تقویم امروز"),
        "web_account": ("برای ورود به داشبورد حساب روی دکمه زیر بزنید.", "u_account", "مشاهده حساب"),
        "web_support": ("برای ورود به پشتیبانی روی دکمه زیر بزنید.", "u_support", "ورود به پشتیبانی"),
        "web_rewards": ("برای ورود به باشگاه جوایز روی دکمه زیر بزنید.", "u_rewards", "مشاهده جوایز"),
        "web_club": ("برای ورود به باشگاه، مأموریت‌ها و جوایز روی دکمه زیر بزنید.", "nav_user:club", "ورود به باشگاه"),
        "web_faq": ("برای مشاهده پاسخ سوال‌های متداول روی دکمه زیر بزنید.", "u_faq", "مشاهده سوالات متداول"),
    }
    if destination in web_destinations:
        text, callback, label = web_destinations[destination]
        await reply(
            update,
            text,
            [[InlineKeyboardButton(label, callback_data=callback)], [InlineKeyboardButton("منوی اصلی", callback_data="home")]],
        )
        return

    await reply(update, user_home_text(user.id), main_menu(user.id))


async def menu_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user:
        return
    register_current_user(update)
    if not _is_any_admin(user.id) and not await _user_has_required_membership(context, user.id):
        text, rows = _force_join_prompt()
        await reply(update, text, rows)
        return
    await reply(update, user_home_text(user.id), main_menu(user.id))


async def signals_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await reply(
        update,
        "<b>مرکز سیگنال‌ها</b>\nسیگنال‌های دوره فعلی، وضعیت زنده و برآیند شخصی شما.",
        [
            [InlineKeyboardButton("مشاهده سیگنال‌ها", callback_data="u_signal_portal")],
            [InlineKeyboardButton("مرکز فرمان", callback_data="home")],
        ],
    )


async def prices_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await reply(
        update,
        "💹 <b>بازار زنده</b>\nقیمت بازار ایران، فارکس، ارز دیجیتال، نفت و سهام.",
        [
            [InlineKeyboardButton("مشاهده قیمت‌ها", callback_data="u_price")],
            [InlineKeyboardButton("مرکز فرمان", callback_data="home")],
        ],
    )


async def account_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await reply(
        update,
        "👤 <b>حساب من</b>\nوضعیت VIP، امتیازها، خریدها و فعالیت‌های شما.",
        [
            [InlineKeyboardButton("ورود به حساب", callback_data="u_account")],
            [InlineKeyboardButton("مرکز فرمان", callback_data="home")],
        ],
    )


async def support_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await reply(
        update,
        "🎫 <b>پشتیبانی</b>\nتیکت جدید ثبت کنید یا پاسخ‌های قبلی را پیگیری کنید.",
        [
            [InlineKeyboardButton("ورود به پشتیبانی", callback_data="u_support")],
            [InlineKeyboardButton("❓ سوالات متداول", callback_data="u_faq")],
            [InlineKeyboardButton("مرکز فرمان", callback_data="home")],
        ],
    )


async def home_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    register_current_user(update)
    await edit(query, user_home_text(query.from_user.id), main_menu(query.from_user.id))
    return ConversationHandler.END


async def user_navigation(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    category = str(query.data or "").split(":", 1)[1] if ":" in str(query.data or "") else ""
    await edit(
        query,
        user_category_text(category, query.from_user.id),
        user_category_menu(category),
    )
    return ConversationHandler.END


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await reply(update, "عملیات لغو شد.", main_menu(update.effective_user.id))
    return ConversationHandler.END


def _ascii_digits(value: str) -> str:
    table = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    return str(value).translate(table)


def _normalize_card_number(value: str) -> str:
    digits = "".join(ch for ch in _ascii_digits(value) if ch.isdigit())
    if len(digits) != 16:
        raise ValueError("شماره کارت باید دقیقاً ۱۶ رقم باشد.")
    return "-".join(digits[index : index + 4] for index in range(0, 16, 4))


def _payment_unavailable_text() -> str:
    return (
        "⚠️ <b>خرید VIP موقتاً غیرفعال است.</b>\n"
        "ادمین باید حداقل یکی از روش‌های پرداخت کارت بانکی یا تتر را کامل و فعال کند."
    )


def _payment_method_ready(db: dict[str, Any], method: str) -> bool:
    clean = str(method or "").strip().lower()
    if clean == "card":
        return card_payment_settings_ready(db)
    if clean == "usdt":
        return usdt_payment_settings_ready(db)
    return False


def _available_payment_methods(db: dict[str, Any]) -> list[str]:
    methods: list[str] = []
    if card_payment_settings_ready(db):
        methods.append("card")
    if usdt_payment_settings_ready(db):
        methods.append("usdt")
    return methods


def _payment_method_label(method: str) -> str:
    return "تتر (USDT)" if str(method).lower() == "usdt" else "کارت بانکی"


def _usdt_amount(toman_amount: int, rate_toman: Any) -> Decimal:
    try:
        rate = Decimal(str(rate_toman))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("نرخ تتر معتبر نیست") from exc
    if rate <= 0:
        raise ValueError("نرخ تتر باید بیشتر از صفر باشد")
    return (Decimal(max(0, int(toman_amount))) / rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _payment_instructions(
    plan: dict[str, Any],
    settings: dict[str, Any],
    method: str,
    *,
    discount_percent: int = 0,
) -> str:
    base_price = int(plan.get("price", 0) or 0)
    final_price = max(0, round(base_price * (100 - max(0, min(100, int(discount_percent)))) / 100))
    if method == "usdt":
        amount = _usdt_amount(final_price, settings.get("usdt_rate_toman", 0))
        return (
            "₮ <b>پرداخت با تتر</b>\n\n"
            f"شبکه: <b>{esc(settings.get('usdt_network') or 'TRC20')}</b>\n"
            f"مقدار قابل پرداخت: <b>{amount} USDT</b>\n"
            f"آدرس کیف پول:\n<code>{esc(settings.get('usdt_wallet_address') or 'تنظیم نشده')}</code>\n\n"
            "پس از واریز، تصویر رسید یا اسکرین‌شات تراکنش را ارسال کنید."
        )
    return (
        "💳 <b>پرداخت با کارت بانکی</b>\n\n"
        f"مبلغ قابل پرداخت: <b>{final_price:,} تومان</b>\n"
        f"شماره کارت: <code>{esc(settings.get('card_number') or 'تنظیم نشده')}</code>\n"
        f"به نام: <b>{esc(settings.get('owner_name') or 'تنظیم نشده')}</b>\n\n"
        "پس از واریز، تصویر فیش را ارسال کنید."
    )


def _order_caption(order: dict[str, Any]) -> str:
    status_labels = {
        "pending": "⏳ در انتظار بررسی",
        "approving": "🔄 در حال تأیید",
        "approved": "✅ تأییدشده",
        "rejected": "❌ ردشده",
    }
    username = str(order.get("username") or "").strip()
    user_label = f"@{esc(username)}" if username else "بدون یوزرنیم"
    method = str(order.get("payment_method") or "card").lower()
    payment_lines = [f"💠 روش پرداخت: <b>{_payment_method_label(method)}</b>"]
    if method == "usdt":
        payment_lines.extend(
            [
                f"₮ مقدار تتر: <b>{esc(order.get('payment_amount_usdt') or '—')} USDT</b>",
                f"🌐 شبکه: <b>{esc(order.get('payment_network') or '—')}</b>",
                f"👛 کیف پول: <code>{esc(order.get('payment_wallet') or '—')}</code>",
            ]
        )
    return (
        "💳 <b>سفارش VIP</b>\n"
        f"👤 {esc(order.get('first_name') or 'کاربر')} — {user_label}\n"
        f"🆔 کاربر: <code>{esc(order.get('user_id'))}</code>\n"
        f"📦 پلن: <b>{esc(order.get('plan_name') or 'VIP استاندارد')}</b> — {int(order.get('duration_days', 30) or 30)} روز\n"
        f"💰 مبلغ پایه: <b>{int(order.get('base_price', order.get('price', 0)) or 0):,} تومان</b>\n"
        f"💵 مبلغ نهایی: <b>{int(order.get('price', 0) or 0):,} تومان</b>\n"
        + "\n".join(payment_lines)
        + "\n"
        f"🎟 تخفیف: <b>{int(order.get('discount_percent', 0) or 0)}٪</b> — "
        f"<code>{esc(order.get('coupon') or '—')}</code>\n"
        f"📦 سفارش: <code>{esc(order.get('order_id'))}</code>\n"
        f"📌 وضعیت: <b>{status_labels.get(str(order.get('status')), esc(order.get('status') or '—'))}</b>\n"
        f"🕒 ثبت: <b>{display_dt(order.get('created_at'))}</b>"
    )


def _order_keyboard(order: dict[str, Any], *, page: int | None = None) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if order.get("status") == "pending":
        rows.append(
            [
                InlineKeyboardButton("✅ تأیید امن", callback_data=f"approve:{order['order_id']}"),
                InlineKeyboardButton("❌ رد", callback_data=f"reject:{order['order_id']}"),
            ]
        )
    if page is not None:
        rows.append([InlineKeyboardButton("🔙 فهرست سفارش‌ها", callback_data=f"a_pending:{max(0, page)}")])
    return InlineKeyboardMarkup(rows)


async def _notify_admins_about_order(bot, order: dict[str, Any]) -> bool:
    caption = _order_caption(order)
    keyboard = _order_keyboard(order)
    success = False
    for admin_id in _admin_ids_for_permission(PERMISSION_PAYMENTS):
        try:
            if order.get("receipt_file_id"):
                await _telegram_request_with_button_fallback(bot.send_photo, 
                    admin_id,
                    order["receipt_file_id"],
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                    reply_markup=keyboard,
                )
            else:
                await _telegram_request_with_button_fallback(bot.send_message, admin_id, caption, parse_mode=ParseMode.HTML, reply_markup=keyboard)
            success = True
        except TelegramError:
            logger.exception("Could not notify admin %s about order %s", admin_id, order.get("order_id"))
    return success


def _notification_retry_at(attempts: int) -> str:
    delay_seconds = min(21_600, 60 * (2 ** min(max(1, attempts), 8)))
    return utc_iso(utc_now() + timedelta(seconds=delay_seconds))


def _notification_due(order: dict[str, Any], prefix: str) -> bool:
    retry_at = parse_dt(order.get(f"{prefix}_notification_next_retry_at"))
    return retry_at is None or retry_at <= utc_now()


def _mark_order_admin_notified(db: dict[str, Any], order_id: str) -> None:
    order = find_vip_order(db, order_id)
    if order:
        order["admin_notified_at"] = utc_iso()
        order["admin_notification_last_error"] = None
        order["admin_notification_next_retry_at"] = None


def _mark_order_admin_notify_failed(db: dict[str, Any], order_id: str) -> None:
    order = find_vip_order(db, order_id)
    if order:
        attempts = int(order.get("admin_notification_attempts", 0) or 0) + 1
        order["admin_notification_attempts"] = attempts
        order["admin_notification_last_error"] = "all admin notifications failed"
        order["admin_notification_next_retry_at"] = _notification_retry_at(attempts)


async def _notify_order_user(bot, order: dict[str, Any]) -> bool:
    status = order.get("status")
    if status == "approved":
        text = (
            "✅ <b>پرداخت شما تأیید شد.</b>\n"
            f"اشتراک تا <b>{display_dt(order.get('expires_at'))}</b> فعال است."
        )
        if order.get("invite_link"):
            text += f"\n\n🔗 لینک یک‌بارمصرف ورود به کانال VIP:\n{esc(order['invite_link'])}"
    elif status == "rejected":
        text = "❌ سفارش VIP شما تأیید نشد. برای پیگیری با پشتیبانی تماس بگیرید."
    else:
        return False
    try:
        await _telegram_request_with_button_fallback(bot.send_message, int(order["user_id"]), text, parse_mode=ParseMode.HTML)
        return True
    except TelegramError:
        logger.exception("Could not notify order user %s for %s", order.get("user_id"), order.get("order_id"))
        return False


def _mark_order_user_notification(db: dict[str, Any], order_id: str, success: bool) -> None:
    order = find_vip_order(db, order_id)
    if not order:
        return
    if success:
        order["user_notified_at"] = utc_iso()
        order["user_notification_last_error"] = None
        order["user_notification_next_retry_at"] = None
    else:
        attempts = int(order.get("user_notification_attempts", 0) or 0) + 1
        order["user_notification_attempts"] = attempts
        order["user_notification_last_error"] = "telegram delivery failed"
        order["user_notification_next_retry_at"] = _notification_retry_at(attempts)


# ───────────────────────────────── VIP purchase ──────────────────────────────
def _vip_plan_label(plan: dict[str, Any]) -> str:
    price = int(plan.get("price", 0) or 0)
    days = int(plan.get("duration_days", 30) or 30)
    marker = "⭐ " if plan.get("highlight") else ""
    return f"{marker}{str(plan.get('name') or 'پلن VIP')} — {price:,} تومان / {days} روز"[:62]


def _vip_plan_detail_text(plan: dict[str, Any], settings: dict[str, Any], status_line: str = "") -> str:
    features = [str(item).strip() for item in plan.get("features", []) if str(item).strip()]
    feature_text = "\n".join(f"• {esc(item)}" for item in features[:8]) or "• دسترسی به امکانات VIP"
    original = int(plan.get("original_price", 0) or 0)
    original_line = f"\nقیمت قبل: <s>{original:,} تومان</s>" if original > int(plan.get("price", 0) or 0) else ""
    active_methods: list[str] = []
    card_digits = "".join(ch for ch in str(settings.get("card_number") or "") if ch.isdigit())
    if len(card_digits) == 16 and str(settings.get("owner_name") or "").strip():
        active_methods.append("کارت بانکی")
    if bool(settings.get("usdt_enabled", False)) and str(settings.get("usdt_wallet_address") or "").strip() and float(settings.get("usdt_rate_toman", 0) or 0) > 0:
        active_methods.append(f"تتر روی شبکه {str(settings.get('usdt_network') or 'TRC20').upper()}")
    method_line = "، ".join(active_methods) or "در حال حاضر روشی فعال نیست"
    return (
        f"💎 <b>{esc(plan.get('name') or 'پلن VIP')}</b>\n\n"
        f"{esc(plan.get('description') or '')}\n\n"
        f"💰 مبلغ: <b>{int(plan.get('price', 0) or 0):,} تومان</b>{original_line}\n"
        f"🗓 مدت: <b>{int(plan.get('duration_days', 30) or 30)} روز</b>\n"
        f"💠 روش‌های پرداخت فعال: <b>{esc(method_line)}</b>\n\n"
        f"<b>امکانات پلن</b>\n{feature_text}{status_line}"
    )


def _user_has_vip_purchase(db: dict[str, Any], user_id: int | str) -> bool:
    uid = str(user_id)
    return any(
        isinstance(order, dict)
        and str(order.get("user_id")) == uid
        and str(order.get("status")) == "approved"
        for order in db.get("vip_orders", [])
    )


async def u_vip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    register_current_user(update)
    db = load_db()
    plans = active_vip_plans(db, user_is_vip=is_vip(db, query.from_user.id), user_has_purchased=_user_has_vip_purchase(db, query.from_user.id))
    with_db(lambda current: record_user_activity(current, query.from_user.id, "vip_page_viewed", source="subscription", detail="vip_plans"))
    vip = db.get("vip_users", {}).get(str(query.from_user.id), {})
    status_lines: list[str] = []
    if is_vip(db, query.from_user.id):
        status_lines.append(f"✅ اشتراک فعال تا: <b>{display_dt(vip.get('expires_at'))}</b>")
    pending = next(
        (
            order for order in reversed(db.get("vip_orders", []))
            if str(order.get("user_id")) == str(query.from_user.id)
            and order.get("status") in {"pending", "approving"}
        ),
        None,
    )
    if pending:
        status_lines.append(f"⏳ سفارش در حال بررسی: <code>{esc(pending.get('order_id'))}</code>")
    rows = [[InlineKeyboardButton(_vip_plan_label(plan), callback_data=f"vip_plan:{int(plan['id'])}")] for plan in plans]
    rows.extend(standard_user_nav(previous_callback="home", previous_label="↩️ منوی اصلی", include_home=False))
    if not plans:
        text_value = "💎 <b>اشتراک VIP</b>\n\nدر حال حاضر پلن فعالی برای خرید وجود ندارد."
    else:
        text_value = (
            "💎 <b>انتخاب پلن اشتراک</b>\n\n"
            "پلن مناسب را انتخاب کنید تا جزئیات، مبلغ و مسیر پرداخت نمایش داده شود.\n\n"
            + ("\n".join(status_lines) if status_lines else "")
        )
    await edit(query, text_value, with_webapp(rows))
    return ConversationHandler.END


async def vip_plan_select(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    try:
        plan_id = int(str(query.data or "").split(":", 1)[1])
    except (TypeError, ValueError):
        await query.answer("پلن نامعتبر است", show_alert=True)
        return
    db = load_db()
    plan = get_vip_plan(db, plan_id)
    available_ids = {int(item.get("id", 0) or 0) for item in active_vip_plans(db, user_is_vip=is_vip(db, query.from_user.id), user_has_purchased=_user_has_vip_purchase(db, query.from_user.id))}
    if not plan or plan_id not in available_ids:
        await query.answer("این پلن در حال حاضر قابل خرید نیست", show_alert=True)
        return
    context.user_data["buy_plan_id"] = plan_id
    context.user_data.pop("buy_payment_method", None)
    context.user_data.pop("buy_coupon", None)
    with_db(lambda current: record_user_activity(current, query.from_user.id, "vip_plan_selected", source="subscription", detail=str(plan_id), metadata={"plan_name": plan.get("name"), "price": int(plan.get("price", 0) or 0)}))
    settings = db.get("vip_settings", {})
    methods = _available_payment_methods(db)
    rows: list[list[InlineKeyboardButton]] = []
    if "card" in methods:
        rows.append([InlineKeyboardButton("💳 پرداخت با کارت بانکی", callback_data="vip_pay_method:card")])
    if "usdt" in methods:
        network = str(settings.get("usdt_network") or "TRC20").upper()
        rows.append([InlineKeyboardButton(f"₮ پرداخت با تتر ({network})", callback_data="vip_pay_method:usdt")])
    rows.extend(standard_user_nav(previous_callback="u_vip", previous_label="↩️ انتخاب پلن"))
    guidance = "\n\nروش پرداخت را انتخاب کنید. پس از پرداخت، تصویر رسید برای بررسی ادمین ارسال می‌شود." if methods else f"\n\n{_payment_unavailable_text()}"
    await edit(query, _vip_plan_detail_text(plan, settings) + guidance, rows)


async def vip_payment_method_select(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    method = str(query.data or "").split(":", 1)[1].strip().lower()
    db = load_db()
    plan = get_vip_plan(db, context.user_data.get("buy_plan_id"))
    if not plan:
        await edit(query, "ابتدا پلن اشتراک را انتخاب کنید.", standard_user_nav(previous_callback="u_vip", previous_label="↩️ انتخاب پلن"))
        return ConversationHandler.END
    if not _payment_method_ready(db, method):
        await edit(query, "❌ این روش پرداخت در حال حاضر فعال یا کامل نیست.", standard_user_nav(previous_callback=f"vip_plan:{plan['id']}", previous_label="↩️ انتخاب روش پرداخت"))
        return ConversationHandler.END
    context.user_data["buy_payment_method"] = method
    context.user_data.pop("buy_coupon", None)
    with_db(lambda current: record_user_activity(current, query.from_user.id, "vip_payment_method_selected", source="subscription", detail=method, metadata={"plan_id": int(plan.get("id", 0) or 0)}))
    rows = [
        [
            InlineKeyboardButton("✅ کد تخفیف دارم", callback_data="buy_has_coupon"),
            InlineKeyboardButton("➡️ ادامه بدون کد", callback_data="buy_no_coupon"),
        ],
        *standard_user_nav(previous_callback=f"vip_plan:{plan['id']}", previous_label="↩️ روش پرداخت"),
    ]
    method_text = _payment_instructions(plan, db.get("vip_settings", {}), method)
    await edit(query, method_text + "\n\nدر صورت داشتن کد تخفیف، آن را در مرحله بعد وارد کنید.", rows)
    return ConversationHandler.END


async def buy_has_coupon(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    db = load_db()
    plan = get_vip_plan(db, context.user_data.get("buy_plan_id"))
    method = str(context.user_data.get("buy_payment_method") or "").lower()
    if not plan:
        await edit(query, "ابتدا پلن اشتراک را انتخاب کنید.", standard_user_nav(previous_callback="u_vip", previous_label="↩️ انتخاب پلن"))
        return ConversationHandler.END
    if not _payment_method_ready(db, method):
        await edit(query, "ابتدا یک روش پرداخت فعال را انتخاب کنید.", standard_user_nav(previous_callback=f"vip_plan:{plan['id']}", previous_label="↩️ انتخاب روش پرداخت"))
        return ConversationHandler.END
    with_db(lambda current: record_user_activity(current, query.from_user.id, "vip_coupon_step", source="subscription", detail=str(plan["id"]), metadata={"payment_method": method}))
    await edit(query, "🎟 کد تخفیف را ارسال کنید:", standard_user_nav(previous_callback=f"vip_pay_method:{method}", previous_label="↩️ روش پرداخت"))
    return BUY_COUPON


async def buy_no_coupon(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    db = load_db()
    plan = get_vip_plan(db, context.user_data.get("buy_plan_id"))
    method = str(context.user_data.get("buy_payment_method") or "").lower()
    if not plan:
        await edit(query, "ابتدا پلن اشتراک را انتخاب کنید.", standard_user_nav(previous_callback="u_vip", previous_label="↩️ انتخاب پلن"))
        return ConversationHandler.END
    if not _payment_method_ready(db, method):
        await edit(query, "ابتدا یک روش پرداخت فعال را انتخاب کنید.", standard_user_nav(previous_callback=f"vip_plan:{plan['id']}", previous_label="↩️ انتخاب روش پرداخت"))
        return ConversationHandler.END
    context.user_data["buy_coupon"] = None
    with_db(lambda current: record_user_activity(current, query.from_user.id, "vip_checkout_started", source="subscription", detail=str(plan["id"]), metadata={"payment_method": method}))
    with_db(lambda current: record_user_activity(current, query.from_user.id, "vip_receipt_requested", source="subscription", detail=str(plan["id"]), metadata={"payment_method": method}))
    instructions = _payment_instructions(plan, db.get("vip_settings", {}), method)
    await edit(query, instructions, standard_user_nav(previous_callback=f"vip_pay_method:{method}", previous_label="↩️ روش پرداخت"))
    return BUY_RECEIPT


async def buy_coupon_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    code = (update.message.text or "").strip().upper()

    def validate(db: dict):
        return validate_discount(db, code, update.effective_user.id)

    valid, message, item = with_db(validate)
    if not valid or not item:
        await reply(update, f"❌ {esc(message)}\nدوباره کد را وارد کنید یا /cancel بزنید.")
        return BUY_COUPON
    context.user_data["buy_coupon"] = code
    context.user_data["buy_discount_percent"] = int(item["percent"])
    db = load_db()
    plan = get_vip_plan(db, context.user_data.get("buy_plan_id"))
    method = str(context.user_data.get("buy_payment_method") or "").lower()
    if not plan:
        await reply(update, "❌ پلن انتخابی پیدا نشد. دوباره از بخش اشتراک شروع کنید.", [[InlineKeyboardButton("انتخاب پلن", callback_data="u_vip")]])
        return ConversationHandler.END
    if not _payment_method_ready(db, method):
        await reply(update, "❌ روش پرداخت انتخاب‌شده دیگر فعال نیست.", [[InlineKeyboardButton("انتخاب روش پرداخت", callback_data=f"vip_plan:{plan['id']}")]])
        return ConversationHandler.END
    price = int(plan.get("price", 0) or 0)
    final_price = max(0, round(price * (100 - int(item["percent"])) / 100))
    with_db(lambda current: record_user_activity(current, update.effective_user.id, "vip_checkout_started", source="subscription", detail=str(plan["id"]), metadata={"coupon": code, "discount": int(item["percent"]), "payment_method": method}))
    if final_price == 0:
        await reply(update, "✅ کوپن ۱۰۰٪ معتبر است؛ سفارش برای تأیید ادمین ثبت می‌شود.")
        await submit_vip_order(update, context, receipt_file_id=None)
        return ConversationHandler.END
    instructions = _payment_instructions(plan, db.get("vip_settings", {}), method, discount_percent=int(item["percent"]))
    await reply(update, f"✅ کوپن <b>{item['percent']}٪</b> اعمال شد.\n\n{instructions}")
    return BUY_RECEIPT


def _create_pending_order(
    db: dict,
    user: Any,
    coupon_code: str | None,
    receipt_file_id: str | None,
    plan_id: int | str | None,
    payment_method: str = "card",
) -> tuple[dict | None, str | None]:
    method = str(payment_method or "card").strip().lower()
    if method not in {"card", "usdt"}:
        return None, "روش پرداخت نامعتبر است."
    if not _payment_method_ready(db, method):
        return None, "روش پرداخت انتخاب‌شده فعال یا کامل نیست."
    existing = next(
        (
            order
            for order in db.setdefault("vip_orders", [])
            if str(order.get("user_id")) == str(user.id)
            and order.get("status") in {"pending", "approving"}
        ),
        None,
    )
    if existing:
        return None, "یک سفارش در حال بررسی دارید."

    plan = get_vip_plan(db, plan_id)
    if not plan or not bool(plan.get("active", True)):
        return None, "پلن اشتراک انتخاب‌شده معتبر یا فعال نیست."
    price = int(plan.get("price", 0) or 0)
    discount = None
    if coupon_code:
        valid, message, discount = validate_discount(db, coupon_code, user.id)
        if not valid or not discount:
            return None, message

    percent = int(discount.get("percent", 0)) if discount else 0
    final_price = max(0, round(price * (100 - percent) / 100))
    if final_price > 0 and not receipt_file_id:
        return None, "برای این سفارش باید تصویر فیش ارسال شود."

    settings = db.get("vip_settings", {})
    payment_snapshot: dict[str, Any] = {"payment_method": method}
    if method == "usdt":
        amount = _usdt_amount(final_price, settings.get("usdt_rate_toman", 0))
        payment_snapshot.update(
            {
                "payment_amount_usdt": format(amount, "f"),
                "payment_network": str(settings.get("usdt_network") or "TRC20").upper(),
                "payment_wallet": str(settings.get("usdt_wallet_address") or ""),
                "payment_rate_toman": float(settings.get("usdt_rate_toman", 0) or 0),
            }
        )
    else:
        payment_snapshot.update(
            {
                "payment_card_number": str(settings.get("card_number") or ""),
                "payment_card_owner": str(settings.get("owner_name") or ""),
            }
        )

    order_id = uuid.uuid4().hex[:10].upper()
    order = {
        "order_id": order_id,
        "user_id": int(user.id),
        "username": user.username or "",
        "first_name": user.first_name or "",
        "plan_id": int(plan.get("id", 0) or 0),
        "plan_name": str(plan.get("name") or "VIP استاندارد"),
        "duration_days": int(plan.get("duration_days", 30) or 30),
        "base_price": price,
        "discount_percent": percent,
        "price": final_price,
        "coupon": coupon_code or "",
        "receipt_file_id": receipt_file_id,
        "status": "pending",
        "created_at": utc_iso(),
        "admin_notified_at": None,
        "admin_notification_attempts": 0,
        "user_notified_at": None,
        "user_notification_attempts": 0,
        **payment_snapshot,
    }
    if discount:
        reserve_discount(discount, order_id, user.id)
    db["vip_orders"].append(order)
    record_user_activity(
        db,
        user.id,
        "vip_order_created",
        source="subscription",
        detail=order_id,
        metadata={"plan_id": order["plan_id"], "plan_name": order["plan_name"], "price": final_price, "coupon": coupon_code or "", "payment_method": method},
    )
    return order, None


async def submit_vip_order(update: Update, context: ContextTypes.DEFAULT_TYPE, receipt_file_id: str | None) -> bool:
    coupon = context.user_data.get("buy_coupon")
    plan_id = context.user_data.get("buy_plan_id")
    payment_method = str(context.user_data.get("buy_payment_method") or "card").lower()
    order, error = with_db(lambda db: _create_pending_order(db, update.effective_user, coupon, receipt_file_id, plan_id, payment_method))
    if not order:
        await reply(update, f"❌ {esc(error or 'ثبت سفارش انجام نشد.')}", main_menu(update.effective_user.id))
        return False

    notified = await _notify_admins_about_order(context.bot, order)
    with_db(
        lambda db: _mark_order_admin_notified(db, order["order_id"])
        if notified
        else _mark_order_admin_notify_failed(db, order["order_id"])
    )
    note = "" if notified else "\n⚠️ اعلان ادمین موقتاً ناموفق بود و ربات خودکار دوباره تلاش می‌کند."
    await reply(
        update,
        f"✅ سفارش <code>{order['order_id']}</code> با روش <b>{_payment_method_label(payment_method)}</b> ثبت شد و در انتظار بررسی است.{note}",
        main_menu(update.effective_user.id),
    )
    context.user_data.pop("buy_coupon", None)
    context.user_data.pop("buy_discount_percent", None)
    context.user_data.pop("buy_plan_id", None)
    context.user_data.pop("buy_payment_method", None)
    return True


async def buy_receipt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    photo = update.message.photo[-1] if update.message and update.message.photo else None
    if not photo:
        await reply(update, "❌ لطفاً فیش را به‌صورت تصویر ارسال کنید.")
        return BUY_RECEIPT
    await submit_vip_order(update, context, photo.file_id)
    return ConversationHandler.END


async def buy_receipt_invalid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await reply(update, "❌ فقط تصویر فیش قابل قبول است. تصویر را ارسال کنید یا /cancel بزنید.")
    return BUY_RECEIPT


async def admin_approve(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_PAYMENTS):
        return
    query = update.callback_query
    await query.answer("در حال تأیید امن…")
    order_id = query.data.split(":", 1)[1]
    admin_id = int(query.from_user.id)

    claimed = with_db(lambda db: claim_vip_order_approval(db, order_id, admin_id))
    if not claimed:
        await mark_callback_message(query, "\n\n⚠️ <b>این سفارش قبلاً پردازش شده یا در حال پردازش است.</b>")
        return

    snapshot = load_db()
    days = int(claimed.get("duration_days") or snapshot.get("vip_settings", {}).get("duration_days", 30) or 30)
    automation = automation_settings(snapshot)
    bonus_days = int(automation.get("early_renewal_bonus_days", 0) or 0) if is_vip(snapshot, claimed["user_id"]) else 0
    days += bonus_days
    expiry = projected_vip_expiry(snapshot, claimed["user_id"], days)
    invite_url: str | None = None
    try:
        invite_url = await restore_vip_channel_access(context.bot, int(claimed["user_id"]), utc_iso(expiry))
        stored = with_db(
            lambda db: store_vip_order_processing_invite(db, order_id, admin_id, invite_url or "")
        )
        if not stored:
            if invite_url:
                await context.bot.revoke_chat_invite_link(
                    chat_id=SETTINGS.private_channel_id,
                    invite_link=invite_url,
                )
            with_db(
                lambda db: release_vip_order_approval(
                    db, order_id, admin_id, "approval claim changed before finalization"
                )
            )
            await mark_callback_message(query, "\n\n⚠️ <b>سفارش توسط عملیات دیگری تغییر کرده است.</b>")
            return
    except Exception as exc:
        logger.exception("Could not prepare VIP channel access for order %s", order_id)
        error_text = str(exc)
        with_db(lambda db, error=error_text: release_vip_order_approval(db, order_id, admin_id, error))
        await mark_callback_message(
            query,
            "\n\n❌ <b>تأیید انجام نشد؛ ساخت لینک یا دسترسی کانال ناموفق بود. سفارش همچنان معلق است.</b>",
        )
        return

    try:
        approved = with_db(
            lambda db: finalize_vip_order_approval(db, order_id, admin_id, invite_url or "", expiry)
        )
    except Exception as exc:
        logger.exception("Could not finalize approved order %s", order_id)
        error_text = str(exc)
        with_db(lambda db, error=error_text: release_vip_order_approval(db, order_id, admin_id, error))
        try:
            if invite_url:
                await context.bot.revoke_chat_invite_link(
                    chat_id=SETTINGS.private_channel_id,
                    invite_link=invite_url,
                )
        except TelegramError:
            logger.exception("Could not revoke unused invite link for order %s", order_id)
        await mark_callback_message(query, "\n\n❌ <b>ثبت نهایی تأیید ناموفق بود؛ سفارش معلق باقی ماند.</b>")
        return

    if not approved:
        try:
            if invite_url:
                await context.bot.revoke_chat_invite_link(
                    chat_id=SETTINGS.private_channel_id,
                    invite_link=invite_url,
                )
        except TelegramError:
            logger.exception("Could not revoke unused invite link for order %s", order_id)
        await mark_callback_message(query, "\n\n⚠️ <b>سفارش توسط عملیات دیگری پردازش شده است.</b>")
        return

    notified = await _notify_order_user(context.bot, approved)
    with_db(lambda db: _mark_order_user_notification(db, order_id, notified))
    suffix = "\n\n✅ <b>تأیید شد و لینک ورود ساخته شد.</b>"
    if not notified:
        suffix += "\n⚠️ ارسال پیام به کاربر ناموفق بود؛ ربات خودکار دوباره تلاش می‌کند."
    await mark_callback_message(query, suffix)



async def admin_reject(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_PAYMENTS):
        return
    query = update.callback_query
    await query.answer()
    order_id = query.data.split(":", 1)[1]

    def reject(db: dict) -> tuple[dict | None, str | None]:
        order = find_vip_order(db, order_id)
        if not order or order.get("status") != "pending":
            return None, "سفارش قبلاً پردازش شده، در حال تأیید است یا وجود ندارد."
        release_discount(db, order)
        order.update(
            {
                "status": "rejected",
                "rejected_at": utc_iso(),
                "rejected_by": int(query.from_user.id),
                "user_notified_at": None,
                "user_notification_attempts": 0,
            }
        )
        audit(db, query.from_user.id, "reject_vip", order_id)
        return dict(order), None

    rejected, error = with_db(reject)
    if not rejected:
        await mark_callback_message(query, f"\n\n⚠️ <b>{esc(error or 'رد سفارش انجام نشد.')}</b>")
        return
    notified = await _notify_order_user(context.bot, rejected)
    with_db(lambda db: _mark_order_user_notification(db, order_id, notified))
    suffix = "\n\n❌ <b>رد شد</b>"
    if not notified:
        suffix += "\n⚠️ پیام کاربر در صف تلاش مجدد قرار گرفت."
    await mark_callback_message(query, suffix)



# ───────────────────────────── Risk calculator ────────────────────────────────
async def u_calc(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    rows = with_webapp([[InlineKeyboardButton(symbol, callback_data=f"calc:{symbol}")] for symbol in SYMBOLS] + back("home"))
    await edit(query, "🧮 <b>ماشین‌حساب مدیریت ریسک</b>\nنماد را انتخاب کنید:", rows)
    return CALC_SYMBOL


async def calc_symbol(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    context.user_data["calc"] = {"symbol": query.data.split(":", 1)[1]}
    await edit(query, "💰 موجودی حساب به دلار را وارد کنید؛ مثال: <code>1000</code>", back("u_calc"))
    return CALC_BALANCE


async def calc_balance(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        context.user_data["calc"]["balance"] = parse_finite_float(update.message.text, positive=True, maximum=1_000_000_000)
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}\nعدد معتبر وارد کنید:")
        return CALC_BALANCE
    rows = [
        [
            InlineKeyboardButton("۰.۵٪", callback_data="risk:0.5"),
            InlineKeyboardButton("۱٪", callback_data="risk:1"),
            InlineKeyboardButton("۲٪", callback_data="risk:2"),
            InlineKeyboardButton("۳٪", callback_data="risk:3"),
        ],
        [InlineKeyboardButton("✏️ ورود دستی", callback_data="risk:manual")],
    ]
    await reply(update, "📉 درصد ریسک را انتخاب کنید:", rows)
    return CALC_RISK


async def calc_risk_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    value = query.data.split(":", 1)[1]
    if value == "manual":
        await edit(query, "📉 درصد ریسک را وارد کنید؛ حداکثر ۲۰:", back("u_calc"))
        return CALC_RISK
    context.user_data["calc"]["risk"] = float(value)
    await edit(query, "📍 قیمت ورود را وارد کنید:", back("u_calc"))
    return CALC_ENTRY


async def calc_risk_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        context.user_data["calc"]["risk"] = parse_finite_float(update.message.text, positive=True, maximum=20)
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return CALC_RISK
    await reply(update, "📍 قیمت ورود را وارد کنید:")
    return CALC_ENTRY


async def calc_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        context.user_data["calc"]["entry"] = parse_finite_float(update.message.text, positive=True, maximum=1_000_000_000_000_000)
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return CALC_ENTRY
    await reply(update, "🛑 قیمت حد ضرر را وارد کنید:")
    return CALC_SL


async def calc_stop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not rate_limit_allow(update.effective_user.id, "risk_calculation", 2):
        await reply(update, "⏳ لطفاً دو ثانیه صبر کنید و دوباره ارسال کنید.")
        return CALC_SL
    try:
        stop = parse_finite_float(update.message.text, positive=True, maximum=1_000_000_000_000_000)
        data = context.user_data["calc"]
        result = calculate_position_size(
            symbol=data["symbol"],
            balance_usd=data["balance"],
            risk_percent=data["risk"],
            entry_price=data["entry"],
            stop_price=stop,
            current_price=data["entry"],
        )
    except (ValueError, KeyError) as exc:
        await reply(update, f"❌ {esc(exc)}", [[InlineKeyboardButton("🔁 شروع دوباره", callback_data="u_calc")]])
        return ConversationHandler.END
    except Exception:
        logger.exception("Risk calculator failed")
        await reply(update, "❌ محاسبه انجام نشد. دوباره تلاش کنید.", [[InlineKeyboardButton("🔁 شروع دوباره", callback_data="u_calc")]])
        return ConversationHandler.END

    with_db(lambda db: record_event(db, update.effective_user.id, "risk_calculator"))
    text = (
        "📊 <b>نتیجه مدیریت ریسک</b>\n\n"
        f"📌 نماد: <b>{esc(result['symbol'])}</b>\n"
        f"💰 موجودی: <b>${data['balance']:,.2f}</b>\n"
        f"📉 مبلغ ریسک: <b>${result['risk_amount']:,.2f}</b>\n"
        f"📏 فاصله ورود تا حد ضرر: <b>{result['distance']:,.6f}</b>\n"
        f"📦 حجم پیشنهادی: <b>{result['lot']:.3f} Lot</b>"
    )
    if result["below_minimum"]:
        text += f"\n⚠️ حجم محاسبه‌شده از حداقل {result['min_lot']} لات کمتر است."
    if result.get("note"):
        text += f"\n\nℹ️ {esc(result['note'])}"
    text += "\n\n<i>این ابزار آموزشی است؛ مشخصات قرارداد بروکر خود را بررسی کنید.</i>"
    await reply(
        update,
        text,
        [[InlineKeyboardButton("🔁 محاسبه دوباره", callback_data="u_calc"), InlineKeyboardButton("🏠 خانه", callback_data="home")]],
    )
    return ConversationHandler.END


# ─────────────────────────────── Market prices ─────────────────────────────────
async def u_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    rows = [
        [InlineKeyboardButton("🇮🇷 دلار، تتر و طلای ایران", callback_data="iran_prices")],
        [InlineKeyboardButton("🪙 قیمت ارزهای دیجیتال", callback_data="crypto_menu")],
        [InlineKeyboardButton("📈 قیمت سهام", callback_data="stock_menu"), InlineKeyboardButton("🛢 قیمت نفت و انرژی", callback_data="price_energy")],
        [InlineKeyboardButton("🔔 هشدار قیمت شخصی", callback_data="price_alerts"), InlineKeyboardButton("🪙 تبدیل تتر به تومان", callback_data="usdt_convert")],
        [InlineKeyboardButton("🥇 GOLD", callback_data="price:XAUUSD"), InlineKeyboardButton("EUR/USD", callback_data="price:EURUSD")],
        [InlineKeyboardButton("GBP/USD", callback_data="price:GBPUSD"), InlineKeyboardButton("USD/JPY", callback_data="price:USDJPY")],
        back("home")[0],
    ]
    await edit(query, "💹 بازار موردنظر را انتخاب کنید:", with_webapp(rows))


async def price_fetch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    symbol = query.data.split(":", 1)[1]
    if not rate_limit_allow(query.from_user.id, f"price:{symbol}", 3):
        await query.answer("لطفاً چند ثانیه صبر کنید.", show_alert=False)
        return
    await query.answer("در حال دریافت…")
    try:
        price = await fetch_price(symbol)
        decimals = 2 if symbol == "XAUUSD" else 5 if symbol != "USDJPY" else 3
        text = f"💹 <b>{esc(symbol)}</b>: <code>{price:,.{decimals}f}</code>"
    except ValueError as exc:
        text = f"❌ {esc(exc)}"
    except Exception:
        logger.exception("Price fetch failed for %s", symbol)
        text = "❌ دریافت قیمت ممکن نشد. کمی بعد دوباره تلاش کنید."
    await edit(
        query,
        text,
        [
            [
                InlineKeyboardButton("🔄 تازه‌سازی", callback_data=f"price:{symbol}"),
                InlineKeyboardButton("🔙 بازگشت", callback_data="u_price"),
            ]
        ],
    )


def _format_crypto_price(value: float | None) -> str:
    if value is None:
        return "—"
    if value >= 1_000:
        return f"${value:,.2f}"
    if value >= 1:
        return f"${value:,.4f}"
    if value >= 0.01:
        return f"${value:,.6f}"
    return f"${value:,.10f}".rstrip("0").rstrip(".")


def _format_compact_usd(value: float | None) -> str:
    if value is None:
        return "—"
    for suffix, divisor in (("T", 1_000_000_000_000), ("B", 1_000_000_000), ("M", 1_000_000), ("K", 1_000)):
        if abs(value) >= divisor:
            return f"${value / divisor:,.2f}{suffix}"
    return f"${value:,.2f}"


def _crypto_quote_text(quote: CryptoQuote) -> str:
    change = quote.change_24h
    if change is None:
        change_text = "—"
    else:
        icon = "🟢" if change >= 0 else "🔴"
        change_text = f"{icon} <b>{change:+.2f}%</b>"
    rank = f"#{quote.market_cap_rank}" if quote.market_cap_rank else "—"
    return "\n".join(
        [
            f"🪙 <b>{esc(quote.name)} ({esc(quote.symbol)})</b>",
            "",
            f"💵 قیمت: <code>{esc(_format_crypto_price(quote.price_usd))}</code>",
            f"📊 تغییر ۲۴ ساعت: {change_text}",
            f"⬆️ سقف ۲۴ ساعت: <code>{esc(_format_crypto_price(quote.high_24h))}</code>",
            f"⬇️ کف ۲۴ ساعت: <code>{esc(_format_crypto_price(quote.low_24h))}</code>",
            f"💧 حجم ۲۴ ساعت: <code>{esc(_format_compact_usd(quote.volume_24h))}</code>",
            f"🏦 ارزش بازار: <code>{esc(_format_compact_usd(quote.market_cap))}</code>",
            f"🏅 رتبه بازار: <b>{esc(rank)}</b>",
            "",
            f"🕒 به‌روزرسانی: <b>{esc(display_dt(quote.updated_at.isoformat()))}</b>",
            f"📡 منبع: <code>{esc(quote.source)}</code>",
            "<i>قیمت‌ها صرفاً اطلاع‌رسانی هستند و ممکن است با صرافی شما اختلاف جزئی داشته باشند.</i>",
        ]
    )


def _crypto_quote_rows(coin_id: str) -> list[list[InlineKeyboardButton]]:
    return [
        [
            InlineKeyboardButton("🔄 تازه‌سازی", callback_data=f"crypto_refresh:{coin_id}"),
            InlineKeyboardButton("🔍 جستجوی ارز", callback_data="crypto_search"),
        ],
        [InlineKeyboardButton("🪙 ارزهای دیجیتال", callback_data="crypto_menu"), InlineKeyboardButton("🔙 بازار", callback_data="u_price")],
    ]


async def crypto_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    popular = popular_crypto_assets()
    rows = [
        [
            InlineKeyboardButton(f"{popular[index].symbol}", callback_data=f"crypto_coin:{popular[index].coin_id}"),
            InlineKeyboardButton(f"{popular[index + 1].symbol}", callback_data=f"crypto_coin:{popular[index + 1].coin_id}"),
        ]
        for index in range(0, min(len(popular), 8), 2)
    ]
    rows.insert(0, [InlineKeyboardButton("🔍 جستجوی نام یا نماد ارز", callback_data="crypto_search")])
    rows.append([InlineKeyboardButton("🔙 بازگشت به قیمت بازار", callback_data="u_price")])
    await edit(
        query,
        "🪙 <b>قیمت ارزهای دیجیتال</b>\n\nنام یا نماد ارز را جستجو کنید؛ مثال: <code>Bitcoin</code>، <code>BTC</code> یا <code>بیت کوین</code>.",
        rows,
    )


async def crypto_search_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    await edit(
        query,
        "🔍 <b>جستجوی ارز دیجیتال</b>\n\nنام یا نماد ارز را ارسال کنید؛ مثال: <code>ETH</code>، <code>Solana</code> یا <code>اتریوم</code>.",
        [[InlineKeyboardButton("🔙 بازگشت", callback_data="crypto_menu")]],
    )
    return CRYPTO_SEARCH_INPUT


async def crypto_search_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_id = update.effective_user.id
    if not rate_limit_allow(user_id, "crypto_search", 2):
        await reply(update, "⏳ لطفاً چند ثانیه صبر کنید و دوباره جستجو کنید.", back("crypto_menu"))
        return CRYPTO_SEARCH_INPUT
    query_text = update.effective_message.text or ""
    try:
        results = await search_crypto(query_text, limit=8)
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}", [[InlineKeyboardButton("🔁 جستجوی دوباره", callback_data="crypto_search")]])
        return CRYPTO_SEARCH_INPUT
    except Exception:
        logger.exception("Crypto search failed for %r", query_text)
        await reply(update, "❌ سرویس جستجوی ارز دیجیتال موقتاً در دسترس نیست.", back("crypto_menu"))
        return ConversationHandler.END

    if not results:
        await reply(
            update,
            "🔎 نتیجه‌ای پیدا نشد. نماد انگلیسی ارز را امتحان کنید؛ مانند <code>BTC</code> یا <code>LINK</code>.",
            [[InlineKeyboardButton("🔁 جستجوی دوباره", callback_data="crypto_search"), InlineKeyboardButton("🔙 بازگشت", callback_data="crypto_menu")]],
        )
        return CRYPTO_SEARCH_INPUT

    rows = []
    for item in results:
        rank = f" #{item.market_cap_rank}" if item.market_cap_rank else ""
        label = f"{item.name} ({item.symbol}){rank}"
        rows.append([InlineKeyboardButton(label[:60], callback_data=f"crypto_pick:{item.coin_id}")])
    rows.append([InlineKeyboardButton("🔁 جستجوی دوباره", callback_data="crypto_search"), InlineKeyboardButton("🔙 بازگشت", callback_data="crypto_menu")])
    await reply(update, f"🔍 نتایج جستجو برای <b>{esc(query_text.strip())}</b>:", rows)
    return CRYPTO_SEARCH_INPUT


async def _show_crypto_quote(query, coin_id: str, *, force: bool = False) -> None:
    if not rate_limit_allow(query.from_user.id, f"crypto_quote:{coin_id}", 2):
        await query.answer("لطفاً چند ثانیه صبر کنید.", show_alert=False)
        return
    await query.answer("در حال دریافت قیمت…")
    try:
        quote = await fetch_crypto_quote(coin_id, force=force)
        text = _crypto_quote_text(quote)
        rows = _crypto_quote_rows(quote.coin_id)
    except ValueError as exc:
        text = f"❌ {esc(exc)}"
        rows = [[InlineKeyboardButton("🔍 جستجوی دوباره", callback_data="crypto_search"), InlineKeyboardButton("🔙 بازگشت", callback_data="crypto_menu")]]
    except Exception:
        logger.exception("Crypto quote failed for %s", coin_id)
        text = "❌ دریافت قیمت این ارز ممکن نشد. کمی بعد دوباره تلاش کنید."
        rows = [[InlineKeyboardButton("🔄 تلاش دوباره", callback_data=f"crypto_refresh:{coin_id}"), InlineKeyboardButton("🔙 بازگشت", callback_data="crypto_menu")]]
    await edit(query, text, rows)


async def crypto_search_pick(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    coin_id = query.data.split(":", 1)[1]
    await _show_crypto_quote(query, coin_id)
    return ConversationHandler.END


async def crypto_coin_view(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    coin_id = query.data.split(":", 1)[1]
    await _show_crypto_quote(query, coin_id, force=query.data.startswith("crypto_refresh:"))


def _stock_quote_text(quote: StockQuote) -> str:
    change = quote.change_percent
    if change is None:
        change_text = "—"
    else:
        icon = "🟢" if change >= 0 else "🔴"
        change_text = f"{icon} <b>{change:+.2f}%</b>"
    volume = f"{quote.volume:,}" if quote.volume is not None else "—"
    return "\n".join(
        [
            f"📈 <b>{esc(quote.symbol)}</b>",
            "",
            f"💵 قیمت: <code>${quote.price:,.4f}</code>" if quote.price is not None else "💵 قیمت: —",
            f"📊 تغییر: {change_text}",
            f"🔓 بازشدن: <code>${quote.open:,.4f}</code>" if quote.open is not None else "🔓 بازشدن: —",
            f"⬆️ سقف: <code>${quote.high:,.4f}</code>" if quote.high is not None else "⬆️ سقف: —",
            f"⬇️ کف: <code>${quote.low:,.4f}</code>" if quote.low is not None else "⬇️ کف: —",
            f"⏮ بسته‌شدن قبلی: <code>${quote.previous_close:,.4f}</code>" if quote.previous_close is not None else "⏮ بسته‌شدن قبلی: —",
            f"📦 حجم: <code>{volume}</code>",
            f"📅 آخرین روز معاملاتی: <b>{esc(quote.latest_trading_day or '—')}</b>",
            "",
            f"📡 منبع: <code>{esc(quote.source)}</code>",
            "<i>ممکن است داده پلن رایگان با تأخیر نمایش داده شود.</i>",
        ]
    )


def _stock_quote_rows(symbol: str) -> list[list[InlineKeyboardButton]]:
    return [
        [
            InlineKeyboardButton("🔄 تازه‌سازی", callback_data=f"stock_refresh:{symbol}"),
            InlineKeyboardButton("🔍 جستجوی سهام", callback_data="stock_search"),
        ],
        [InlineKeyboardButton("📈 سهام محبوب", callback_data="stock_menu"), InlineKeyboardButton("🔙 بازار", callback_data="u_price")],
    ]


async def stock_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    popular = popular_stocks()
    rows: list[list[InlineKeyboardButton]] = [[InlineKeyboardButton("🔍 جستجوی شرکت یا نماد", callback_data="stock_search")]]
    for index in range(0, len(popular), 2):
        pair = popular[index : index + 2]
        rows.append([InlineKeyboardButton(symbol, callback_data=f"stock_quote:{symbol}") for symbol, _ in pair])
    rows.append([InlineKeyboardButton("🔙 بازگشت به قیمت بازار", callback_data="u_price")])
    await edit(
        query,
        "📈 <b>قیمت سهام جهانی</b>\n\nنماد یا نام شرکت را جستجو کنید؛ مثال: <code>AAPL</code>، <code>Microsoft</code> یا <code>NVIDIA</code>.",
        rows,
    )


async def stock_search_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    await edit(
        query,
        "🔍 <b>جستجوی سهام</b>\n\nنام شرکت یا نماد بورسی را ارسال کنید.",
        [[InlineKeyboardButton("🔙 بازگشت", callback_data="stock_menu")]],
    )
    return STOCK_SEARCH_INPUT


async def stock_search_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_id = update.effective_user.id
    if not rate_limit_allow(user_id, "stock_search", 5):
        await reply(update, "⏳ لطفاً چند ثانیه صبر کنید.", back("stock_menu"))
        return STOCK_SEARCH_INPUT
    term = update.effective_message.text or ""
    try:
        results = await search_stocks(term, limit=8)
    except (ValueError, RuntimeError) as exc:
        await reply(update, f"❌ {esc(exc)}", [[InlineKeyboardButton("🔁 جستجوی دوباره", callback_data="stock_search")]])
        return STOCK_SEARCH_INPUT
    except Exception:
        logger.exception("Stock search failed for %r", term)
        await reply(update, "❌ دریافت نتیجه جستجوی سهام ممکن نشد.", back("stock_menu"))
        return ConversationHandler.END
    if not results:
        await reply(
            update,
            "🔎 نتیجه‌ای پیدا نشد. نماد انگلیسی شرکت را امتحان کنید.",
            [[InlineKeyboardButton("🔁 جستجوی دوباره", callback_data="stock_search"), InlineKeyboardButton("🔙 بازگشت", callback_data="stock_menu")]],
        )
        return STOCK_SEARCH_INPUT
    rows = []
    for item in results:
        suffix = f" | {item.region}" if item.region else ""
        rows.append([InlineKeyboardButton(f"{item.symbol} — {item.name}{suffix}"[:62], callback_data=f"stock_pick:{item.symbol}")])
    rows.append([InlineKeyboardButton("🔁 جستجوی دوباره", callback_data="stock_search"), InlineKeyboardButton("🔙 بازگشت", callback_data="stock_menu")])
    await reply(update, f"🔍 نتایج برای <b>{esc(term.strip())}</b>:", rows)
    return STOCK_SEARCH_INPUT


async def _show_stock_quote(query, symbol: str, *, force: bool = False) -> None:
    if not rate_limit_allow(query.from_user.id, f"stock_quote:{symbol}", 5):
        await query.answer("لطفاً چند ثانیه صبر کنید.", show_alert=False)
        return
    await query.answer("در حال دریافت قیمت…")
    try:
        quote = await fetch_stock_quote(symbol, force=force)
        text = _stock_quote_text(quote)
        rows = _stock_quote_rows(quote.symbol)
    except (ValueError, RuntimeError) as exc:
        text = f"❌ {esc(exc)}"
        rows = [[InlineKeyboardButton("🔍 جستجوی دوباره", callback_data="stock_search"), InlineKeyboardButton("🔙 بازگشت", callback_data="stock_menu")]]
    except Exception:
        logger.exception("Stock quote failed for %s", symbol)
        text = "❌ دریافت قیمت این سهم ممکن نشد."
        rows = [[InlineKeyboardButton("🔄 تلاش دوباره", callback_data=f"stock_refresh:{symbol}"), InlineKeyboardButton("🔙 بازگشت", callback_data="stock_menu")]]
    await edit(query, text, rows)


async def stock_search_pick(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    symbol = query.data.split(":", 1)[1]
    await _show_stock_quote(query, symbol)
    return ConversationHandler.END


async def stock_quote_view(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    symbol = query.data.split(":", 1)[1]
    await _show_stock_quote(query, symbol, force=query.data.startswith("stock_refresh:"))


def _format_iran_quote(icon: str, quote: IranMarketQuote) -> str:
    change = ""
    if quote.change_percent is not None:
        arrow = "🟢" if quote.change_percent >= 0 else "🔴"
        change = f"  {arrow} <b>{quote.change_percent:+.2f}%</b>"
    estimate = " <i>(برآوردی)</i>" if quote.estimated else ""
    return f"{icon} <b>{esc(quote.title)}</b>: <code>{quote.price:,.0f}</code> {esc(quote.unit)}{change}{estimate}"


async def iran_prices(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not rate_limit_allow(query.from_user.id, "iran_prices", 4):
        await query.answer("لطفاً چند ثانیه صبر کنید.", show_alert=False)
        return
    await query.answer("در حال دریافت قیمت‌های ایران…")
    force = str(query.data or "") == "iran_prices_refresh"
    try:
        snapshot = await fetch_iran_market_snapshot(force=force)
        updated = display_dt(snapshot.fetched_at)
        lines = [
            "🇮🇷 <b>قیمت بازار ایران</b>",
            "",
            _format_iran_quote("💵", snapshot.dollar),
            _format_iran_quote("🪙", snapshot.tether),
            _format_iran_quote("🥇", snapshot.gold18),
            "",
            f"🕒 آخرین به‌روزرسانی: <b>{esc(updated)}</b>",
            f"📡 منبع: <code>{esc(' | '.join(snapshot.sources))}</code>",
        ]
        if snapshot.stale:
            lines.append("⚠️ سرویس زنده موقتاً قطع است؛ آخرین قیمت ذخیره‌شده نمایش داده می‌شود.")
        if snapshot.dollar.estimated or snapshot.gold18.estimated:
            lines.append("ℹ️ موارد برآوردی از قیمت زنده تتر ایران و انس جهانی محاسبه شده‌اند.")
        lines.append("<i>قیمت‌ها صرفاً اطلاع‌رسانی هستند و ممکن است با بازار لحظه‌ای اختلاف داشته باشند.</i>")
        text = "\n".join(lines)
    except Exception:
        logger.exception("Iran market prices failed")
        text = "❌ دریافت قیمت دلار، تتر و طلای ایران ممکن نشد. کمی بعد دوباره تلاش کنید."
    await edit(
        query,
        text,
        [[
            InlineKeyboardButton("🔄 تازه‌سازی", callback_data="iran_prices_refresh"),
            InlineKeyboardButton("🔙 بازگشت", callback_data="u_price"),
        ]],
    )



async def _market_snapshot_for_display(*, force: bool = False) -> dict[str, Any]:
    previous = with_db(lambda db: latest_snapshot(db))
    try:
        snapshot = await build_market_snapshot(force=force)
        if isinstance(previous, dict) and previous:
            stale_sources: list[str] = []
            for key in ("calendar", "news", "quotes", "fred", "world_bank", "energy", "filings"):
                current = snapshot.get(key)
                old_value = previous.get(key)
                if not current and old_value:
                    snapshot[key] = old_value
                    stale_sources.append(key)
            if stale_sources:
                snapshot["stale_sources"] = stale_sources
                snapshot["outlooks"] = build_outlooks(snapshot)
        with_db(lambda db: save_snapshot(db, snapshot))
        return snapshot
    except Exception:
        logger.exception("Market intelligence collection failed")
        return previous


def _calendar_user_rows(period: str) -> list[list[InlineKeyboardButton]]:
    return [
        [
            InlineKeyboardButton("امروز", callback_data="u_calendar:today"),
            InlineKeyboardButton("فردا", callback_data="u_calendar:tomorrow"),
            InlineKeyboardButton("۷ روز", callback_data="u_calendar:week"),
        ],
        [
            InlineKeyboardButton("🔄 تازه‌سازی", callback_data=f"u_calendar_refresh:{period}"),
            InlineKeyboardButton("🏠 منوی اصلی", callback_data="home"),
        ],
    ]


async def user_economic_calendar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    data = str(query.data or "")
    period = data.split(":", 1)[1] if ":" in data else "today"
    if period not in {"today", "tomorrow", "week"}:
        period = "today"
    force = data.startswith("u_calendar_refresh:")
    if not rate_limit_allow(query.from_user.id, "economic_calendar", 5):
        await query.answer("لطفاً چند ثانیه صبر کنید.")
        return
    await query.answer("در حال دریافت تقویم…")
    snapshot = await _market_snapshot_for_display(force=force)
    events = snapshot.get("calendar", []) if isinstance(snapshot, dict) else []
    if not isinstance(events, list) or not events:
        await edit(
            query,
            "⚠️ تقویم اقتصادی موقتاً در دسترس نیست. آخرین داده معتبر پس از برقراری اتصال نمایش داده می‌شود.",
            _calendar_user_rows(period),
        )
        return
    await edit(query, render_public_calendar(events, period=period), _calendar_user_rows(period))


def _calendar_admin_rows(context: ContextTypes.DEFAULT_TYPE) -> list[list[InlineKeyboardButton]]:
    events = context.user_data.get("mi_calendar_events", [])
    selected = set(context.user_data.get("mi_calendar_selected", set()))
    period = str(context.user_data.get("mi_calendar_period") or "today")
    include_analysis = bool(context.user_data.get("mi_calendar_analysis", False))
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton("امروز", callback_data="mi_calendar_period:today"),
            InlineKeyboardButton("فردا", callback_data="mi_calendar_period:tomorrow"),
            InlineKeyboardButton("۷ روز", callback_data="mi_calendar_period:week"),
        ]
    ]
    for index, event in enumerate(events[:18]):
        mark = "☑️" if index in selected else "⬜️"
        title = str(event.get("title_fa") or event.get("title") or "خبر")[:28]
        currency = str(event.get("currency") or "")
        rows.append(
            [
                InlineKeyboardButton(f"{mark} {currency} | {title}", callback_data=f"mi_calendar_toggle:{index}"),
                InlineKeyboardButton("جزئیات", callback_data=f"mi_calendar_detail:{index}"),
            ]
        )
    rows.extend(
        [
            [
                InlineKeyboardButton(
                    f"تحلیل در پیام: {'روشن' if include_analysis else 'خاموش'}",
                    callback_data="mi_calendar_analysis_toggle",
                ),
                InlineKeyboardButton("🔄 بروزرسانی", callback_data=f"mi_admin_calendar_refresh:{period}"),
            ],
            [
                InlineKeyboardButton("📢 ارسال عمومی", callback_data="mi_calendar_send:public"),
                InlineKeyboardButton("🔒 ارسال VIP", callback_data="mi_calendar_send:private"),
            ],
            [InlineKeyboardButton("📣 ارسال هر دو", callback_data="mi_calendar_send:both")],
            [InlineKeyboardButton("🔙 مرکز اخبار", callback_data="a_market_intel")],
        ]
    )
    return rows


def _calendar_admin_text(context: ContextTypes.DEFAULT_TYPE) -> str:
    events = context.user_data.get("mi_calendar_events", [])
    selected = set(context.user_data.get("mi_calendar_selected", set()))
    period = str(context.user_data.get("mi_calendar_period") or "today")
    labels = {"today": "امروز", "tomorrow": "فردا", "week": "هفت روز آینده"}
    lines = [
        f"🗓 <b>تقویم اقتصادی {labels.get(period, 'امروز')}</b>",
        "",
        f"خبرهای مهم/متوسط: <b>{len(events)}</b>",
        f"انتخاب‌شده برای انتشار: <b>{len(selected)}</b>",
        "",
        "روی هر خبر تیک بزنید؛ جزئیات، Forecast/Previous/Actual و تحلیل اثر فقط در این پنل دیده می‌شود.",
    ]
    return "\n".join(lines)


async def market_admin_calendar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MARKET_INTELLIGENCE):
        return
    query = update.callback_query
    data = str(query.data or "")
    force = data.startswith("mi_admin_calendar_refresh:")
    period = data.split(":", 1)[1] if ":" in data else str(context.user_data.get("mi_calendar_period") or "today")
    if period not in {"today", "tomorrow", "week"}:
        period = "today"
    await query.answer("در حال دریافت تقویم…")
    snapshot = await _market_snapshot_for_display(force=force)
    raw_events = snapshot.get("calendar", []) if isinstance(snapshot, dict) else []
    events = filter_economic_events(raw_events if isinstance(raw_events, list) else [], period=period, min_impact="medium")
    context.user_data["mi_calendar_events"] = events[:30]
    context.user_data["mi_calendar_selected"] = set()
    context.user_data["mi_calendar_period"] = period
    context.user_data.setdefault("mi_calendar_analysis", False)
    await edit(query, _calendar_admin_text(context), _calendar_admin_rows(context))


async def market_admin_calendar_period(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await market_admin_calendar(update, context)


async def market_admin_calendar_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MARKET_INTELLIGENCE):
        return
    query = update.callback_query
    index = int(str(query.data).split(":", 1)[1])
    events = context.user_data.get("mi_calendar_events", [])
    if not isinstance(events, list) or not (0 <= index < len(events)):
        await query.answer("فهرست منقضی شده؛ دوباره بروزرسانی کنید.", show_alert=True)
        return
    selected = set(context.user_data.get("mi_calendar_selected", set()))
    if index in selected:
        selected.remove(index)
    else:
        selected.add(index)
    context.user_data["mi_calendar_selected"] = selected
    await query.answer("انتخاب شد")
    await edit(query, _calendar_admin_text(context), _calendar_admin_rows(context))


async def market_admin_calendar_detail(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MARKET_INTELLIGENCE):
        return
    query = update.callback_query
    index = int(str(query.data).split(":", 1)[1])
    events = context.user_data.get("mi_calendar_events", [])
    if not isinstance(events, list) or not (0 <= index < len(events)):
        await query.answer("فهرست منقضی شده است.", show_alert=True)
        return
    await query.answer()
    await edit(
        query,
        render_admin_calendar_event(events[index]),
        [[InlineKeyboardButton("🔙 فهرست تقویم", callback_data=f"mi_calendar_back:{context.user_data.get('mi_calendar_period', 'today')}")]],
    )


async def market_admin_calendar_analysis_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MARKET_INTELLIGENCE):
        return
    query = update.callback_query
    context.user_data["mi_calendar_analysis"] = not bool(context.user_data.get("mi_calendar_analysis", False))
    await query.answer("تنظیم شد")
    await edit(query, _calendar_admin_text(context), _calendar_admin_rows(context))


async def market_admin_calendar_send(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MARKET_INTELLIGENCE):
        return
    query = update.callback_query
    destination = str(query.data).split(":", 1)[1]
    events = context.user_data.get("mi_calendar_events", [])
    selected = sorted(set(context.user_data.get("mi_calendar_selected", set())))
    if not isinstance(events, list) or not selected:
        await query.answer("حداقل یک خبر را انتخاب کنید.", show_alert=True)
        return
    text = render_selected_calendar_events(
        events,
        selected,
        include_analysis=bool(context.user_data.get("mi_calendar_analysis", False)),
    )
    await query.answer("در حال انتشار…")
    message_ids: list[int] = []
    errors: list[str] = []
    for channel_id in _market_explicit_channels(destination):
        try:
            for chunk in chunk_text(text, 3900):
                message = await _telegram_request_with_button_fallback(context.bot.send_message, 
                    chat_id=channel_id,
                    text=chunk,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )
                message_ids.append(int(message.message_id))
        except TelegramError as exc:
            errors.append(f"{channel_id}:{exc.__class__.__name__}")
    def _record(db: dict[str, Any]) -> None:
        root = ensure_market_intelligence(db)
        rows = root.setdefault("calendar_publications", [])
        rows.append(
            {
                "created_at": datetime.now(UTC).isoformat(),
                "created_by": str(query.from_user.id),
                "destination": destination,
                "event_ids": [str(events[i].get("id") or "") for i in selected if 0 <= i < len(events)],
                "include_analysis": bool(context.user_data.get("mi_calendar_analysis", False)),
                "message_ids": message_ids,
                "errors": errors,
            }
        )
        root["calendar_publications"] = rows[-300:]
        audit(db, query.from_user.id, "economic_calendar_publish", f"{destination}:{len(selected)}")
    with_db(_record)
    if message_ids:
        context.user_data["mi_calendar_selected"] = set()
        warning = f"\n⚠️ خطای بخشی: <code>{esc(', '.join(errors))}</code>" if errors else ""
        await edit(query, f"✅ {len(selected)} خبر تقویم منتشر شد.{warning}", [[InlineKeyboardButton("🔙 مرکز اخبار", callback_data="a_market_intel")]])
    else:
        await edit(query, f"❌ انتشار انجام نشد: <code>{esc(', '.join(errors) or 'کانال تنظیم نشده')}</code>", _calendar_admin_rows(context))


def _market_user_rows() -> list[list[InlineKeyboardButton]]:
    return [
        [InlineKeyboardButton("🛢 قیمت نفت و انرژی", callback_data="price_energy"), InlineKeyboardButton("📈 قیمت سهام", callback_data="stock_menu")],
        [InlineKeyboardButton("🔄 بروزرسانی", callback_data="mi_refresh"), InlineKeyboardButton("🔙 خانه", callback_data="home")],
    ]


async def u_market_intel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Legacy entry point: keep old buttons alive but route users to the new,
    # public-safe economic calendar instead of exposing provider news details.
    query = update.callback_query
    if not rate_limit_allow(query.from_user.id, "economic_calendar", 5):
        await query.answer("لطفاً چند ثانیه صبر کنید.")
        return
    await query.answer("در حال دریافت خبرهای مهم امروز…")
    snapshot = await _market_snapshot_for_display(force=str(query.data or "") == "mi_refresh")
    events = snapshot.get("calendar", []) if isinstance(snapshot, dict) else []
    if not isinstance(events, list) or not events:
        await edit(query, "⚠️ تقویم اقتصادی موقتاً در دسترس نیست.", _calendar_user_rows("today"))
        return
    await edit(query, render_public_calendar(events, period="today"), _calendar_user_rows("today"))


async def market_energy_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not rate_limit_allow(query.from_user.id, "market_energy", 8):
        await query.answer("لطفاً چند ثانیه صبر کنید.", show_alert=False)
        return
    await query.answer("در حال دریافت قیمت نفت…")
    snapshot = await _market_snapshot_for_display(force=False)
    text = render_energy(snapshot) if snapshot else "⚠️ داده نفت و انرژی در دسترس نیست."
    await edit(
        query,
        text,
        [[InlineKeyboardButton("🔄 بروزرسانی", callback_data="price_energy"), InlineKeyboardButton("🔙 قیمت بازار", callback_data="u_price")]],
    )


async def market_intel_view(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MARKET_INTELLIGENCE):
        return
    query = update.callback_query
    await query.answer("در حال آماده‌سازی…")
    key = query.data.split(":", 1)[1]
    snapshot = await _market_snapshot_for_display(force=False)
    renderers = {
        "gold": lambda value: render_outlook(value, "gold"),
        "eurusd": lambda value: render_outlook(value, "eurusd"),
        "news": render_news,
        "economy": render_economy,
        "energy": render_energy,
        "filings": render_filings,
    }
    renderer = renderers.get(key)
    text = renderer(snapshot) if renderer and snapshot else "⚠️ داده این بخش در دسترس نیست."
    await edit(
        query,
        text,
        [[InlineKeyboardButton("🔄 بروزرسانی", callback_data=f"mi_view:{key}"), InlineKeyboardButton("🔙 مرکز ادمین", callback_data="a_market_intel")]],
    )


async def market_latest_brief(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer("گزارش‌های کامل پس از تأیید ادمین در کانال منتشر می‌شوند.", show_alert=True)


def _market_admin_panel_text(root: dict[str, Any]) -> str:
    settings = root.get("settings", {}) if isinstance(root.get("settings"), dict) else {}
    latest_pending = None
    for row in reversed(root.get("briefings", [])):
        if isinstance(row, dict) and row.get("status") == "pending":
            latest_pending = row
            break
    destination_labels = {"public": "کانال عمومی", "private": "کانال VIP", "both": "هر دو کانال"}
    states = api_states()
    ready_count = sum(1 for state in states if state.configured)
    lines = [
        "📰 <b>مرکز اخبار، اقتصاد و تحلیل بازار</b>",
        "",
        f"🤖 تولید خودکار صبحگاهی: {'✅ روشن' if settings.get('auto_generate', True) else '❌ خاموش'}",
        f"🕒 زمان تولید: <b>{esc(settings.get('morning_time') or '07:30')}</b> ({esc(SETTINGS.timezone)})",
        f"📣 مقصد انتشار پس از تأیید: <b>{destination_labels.get(str(settings.get('destination')), 'کانال عمومی')}</b>",
        f"🔌 منابع آماده: <b>{ready_count}/{len(states)}</b>",
        f"⏳ گزارش در انتظار تأیید: <b>{'#' + str(latest_pending.get('id')) if latest_pending else 'ندارد'}</b>",
        "",
        "گزارش صبحگاهی هیچ‌وقت بدون تأیید ادمین در کانال منتشر نمی‌شود.",
    ]
    return "\n".join(lines)


def _market_admin_rows(root: dict[str, Any]) -> list[list[InlineKeyboardButton]]:
    settings = root.get("settings", {}) if isinstance(root.get("settings"), dict) else {}
    latest_pending = next(
        (row for row in reversed(root.get("briefings", [])) if isinstance(row, dict) and row.get("status") == "pending"),
        None,
    )
    destination_labels = {"public": "عمومی", "private": "VIP", "both": "هر دو"}
    rows = [
        [
            InlineKeyboardButton("🗓 تقویم اقتصادی", callback_data="mi_admin_calendar"),
            InlineKeyboardButton("📰 خبرهای تحلیلی", callback_data="mi_admin_news"),
        ],
        [InlineKeyboardButton("🧠 ساخت گزارش صبحگاهی", callback_data="mi_admin_generate")],
        [
            InlineKeyboardButton("🥇 سناریوی طلا", callback_data="mi_admin_scenario:gold"),
            InlineKeyboardButton("💶 سناریوی EUR/USD", callback_data="mi_admin_scenario:eurusd"),
        ],
        [
            InlineKeyboardButton("🌍 جزئیات اقتصاد", callback_data="mi_view:economy"),
            InlineKeyboardButton("🏢 گزارش‌های SEC", callback_data="mi_view:filings"),
        ],
    ]
    if latest_pending:
        rows.append([InlineKeyboardButton(f"✅ بررسی گزارش #{latest_pending.get('id')}", callback_data=f"mi_admin_review:{latest_pending.get('id')}")])
    rows.extend(
        [
            [
                InlineKeyboardButton(
                    f"صبحگاهی: {'روشن' if settings.get('auto_generate', True) else 'خاموش'}",
                    callback_data="mi_admin_toggle:auto_generate",
                ),
                InlineKeyboardButton(
                    f"مقصد: {destination_labels.get(str(settings.get('destination')), 'عمومی')}",
                    callback_data="mi_admin_destination",
                ),
            ],
            [
                InlineKeyboardButton("07:00", callback_data="mi_admin_time:0700"),
                InlineKeyboardButton("07:30", callback_data="mi_admin_time:0730"),
                InlineKeyboardButton("08:00", callback_data="mi_admin_time:0800"),
                InlineKeyboardButton("08:30", callback_data="mi_admin_time:0830"),
            ],
            [
                InlineKeyboardButton("📐 ارزیابی سناریوها", callback_data="mi_scenario_performance"),
                InlineKeyboardButton("🔌 وضعیت APIها", callback_data="mi_admin_apis"),
            ],
            [InlineKeyboardButton("🔙 پنل ادمین", callback_data="admin_home")],
        ]
    )
    return rows


async def a_market_intel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MARKET_INTELLIGENCE):
        return
    query = update.callback_query
    await query.answer()
    root = with_db(lambda db: dict(ensure_market_intelligence(db)))
    await edit(query, _market_admin_panel_text(root), _market_admin_rows(root))


def _market_explicit_channels(destination: str) -> list[int]:
    channels: list[int] = []
    if destination in {"public", "both"} and SETTINGS.public_channel_id:
        channels.append(int(SETTINGS.public_channel_id))
    if destination in {"private", "both"} and SETTINGS.private_channel_id:
        channels.append(int(SETTINGS.private_channel_id))
    return channels


async def _publish_market_text(bot, text: str, destination: str) -> tuple[list[int], list[str]]:
    message_ids: list[int] = []
    errors: list[str] = []
    for channel_id in _market_explicit_channels(destination):
        try:
            for part in chunk_text(text, 3900):
                message = await _telegram_request_with_button_fallback(bot.send_message, 
                    channel_id,
                    part,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )
                message_ids.append(int(message.message_id))
        except TelegramError as exc:
            errors.append(f"{channel_id}:{exc.__class__.__name__}")
    return message_ids, errors


def _market_news_selection_text(snapshot: dict[str, Any], selected: set[int]) -> str:
    news = snapshot.get("news", []) if isinstance(snapshot.get("news"), list) else []
    lines = ["📰 <b>انتخاب خبرهای مهم برای انتشار</b>", "", "روی شماره هر خبر بزنید تا تیک بخورد:", ""]
    if not news:
        lines.append("⚠️ خبری در Snapshot فعلی وجود ندارد.")
    for index, item in enumerate(news[:12]):
        icon = "✅" if index in selected else "▫️"
        lines.append(f"{icon} <b>{index + 1}.</b> {esc(str(item.get('title') or 'بدون عنوان')[:230])}")
    lines.extend(["", f"انتخاب‌شده: <b>{len(selected)}</b>"])
    return "\n".join(lines)


def _market_news_selection_rows(count: int, selected: set[int]) -> list[list[InlineKeyboardButton]]:
    buttons = [
        InlineKeyboardButton(f"{'✅' if index in selected else '▫️'} {index + 1}", callback_data=f"mi_news_toggle:{index}")
        for index in range(min(12, count))
    ]
    rows = [buttons[index : index + 4] for index in range(0, len(buttons), 4)]
    rows.extend(
        [
            [
                InlineKeyboardButton("📢 ارسال عمومی", callback_data="mi_news_send:public"),
                InlineKeyboardButton("🔒 ارسال VIP", callback_data="mi_news_send:private"),
            ],
            [InlineKeyboardButton("📡 ارسال هر دو", callback_data="mi_news_send:both")],
            [InlineKeyboardButton("🔄 دریافت خبر تازه", callback_data="mi_admin_news_refresh"), InlineKeyboardButton("🔙 مرکز اخبار", callback_data="a_market_intel")],
        ]
    )
    return rows


async def market_admin_news(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MARKET_INTELLIGENCE):
        return
    query = update.callback_query
    force = str(query.data or "") == "mi_admin_news_refresh"
    await query.answer("در حال دریافت خبرها…")
    snapshot = await _market_snapshot_for_display(force=force)
    context.user_data["mi_news_selected"] = set()
    context.user_data["mi_news_snapshot"] = snapshot or {}
    news = snapshot.get("news", []) if isinstance(snapshot, dict) and isinstance(snapshot.get("news"), list) else []
    await edit(query, _market_news_selection_text(snapshot or {}, set()), _market_news_selection_rows(len(news), set()))


async def market_admin_news_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MARKET_INTELLIGENCE):
        return
    query = update.callback_query
    index = int(query.data.split(":", 1)[1])
    selected = context.user_data.setdefault("mi_news_selected", set())
    if not isinstance(selected, set):
        selected = set()
        context.user_data["mi_news_selected"] = selected
    if index in selected:
        selected.remove(index)
    else:
        selected.add(index)
    await query.answer("انتخاب بروزرسانی شد")
    snapshot = context.user_data.get("mi_news_snapshot")
    if not isinstance(snapshot, dict):
        snapshot = with_db(lambda db: latest_snapshot(db))
    news = snapshot.get("news", []) if isinstance(snapshot.get("news"), list) else []
    selected.intersection_update(range(len(news)))
    await edit(query, _market_news_selection_text(snapshot, selected), _market_news_selection_rows(len(news), selected))


async def market_admin_news_send(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MARKET_INTELLIGENCE):
        return
    query = update.callback_query
    destination = query.data.split(":", 1)[1]
    selected = context.user_data.get("mi_news_selected", set())
    if not isinstance(selected, set) or not selected:
        await query.answer("حداقل یک خبر را انتخاب کنید.", show_alert=True)
        return
    snapshot = context.user_data.get("mi_news_snapshot")
    if not isinstance(snapshot, dict):
        snapshot = with_db(lambda db: latest_snapshot(db))
    text = render_selected_news(snapshot, sorted(selected))
    await query.answer("در حال انتشار…")
    message_ids, errors = await _publish_market_text(context.bot, text, destination)
    with_db(
        lambda db: audit(
            db,
            query.from_user.id,
            "market_selected_news_publish",
            f"{destination}:{','.join(str(index) for index in sorted(selected))}:{len(message_ids)}",
        )
    )
    if message_ids:
        context.user_data["mi_news_selected"] = set()
        context.user_data.pop("mi_news_snapshot", None)
        warning = f"\n⚠️ خطای بخشی: <code>{esc(', '.join(errors))}</code>" if errors else ""
        await edit(query, f"✅ {len(selected)} خبر منتخب منتشر شد.{warning}", [[InlineKeyboardButton("🔙 مرکز اخبار", callback_data="a_market_intel")]])
    else:
        await edit(query, f"❌ انتشار انجام نشد: <code>{esc(', '.join(errors) or 'کانال تنظیم نشده')}</code>", [[InlineKeyboardButton("🔙 انتخاب خبرها", callback_data="mi_admin_news")]])


def _market_scenario_rows(asset: str) -> list[list[InlineKeyboardButton]]:
    return [
        [
            InlineKeyboardButton("📢 ارسال عمومی", callback_data=f"mi_scenario_send:{asset}:public"),
            InlineKeyboardButton("🔒 ارسال VIP", callback_data=f"mi_scenario_send:{asset}:private"),
        ],
        [InlineKeyboardButton("📡 ارسال هر دو", callback_data=f"mi_scenario_send:{asset}:both")],
        [InlineKeyboardButton("🔄 بروزرسانی", callback_data=f"mi_admin_scenario:{asset}"), InlineKeyboardButton("🔙 مرکز اخبار", callback_data="a_market_intel")],
    ]


async def market_admin_scenario(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MARKET_INTELLIGENCE):
        return
    query = update.callback_query
    asset = query.data.split(":", 1)[1]
    if asset not in {"gold", "eurusd"}:
        await query.answer("سناریو نامعتبر است.", show_alert=True)
        return
    await query.answer("در حال ساخت سناریو…")
    snapshot = await _market_snapshot_for_display(force=False)
    text = render_outlook(snapshot, asset) if snapshot else "⚠️ داده کافی برای سناریو وجود ندارد."
    await edit(query, text, _market_scenario_rows(asset))


async def market_admin_scenario_send(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MARKET_INTELLIGENCE):
        return
    query = update.callback_query
    _, asset, destination = query.data.split(":", 2)
    if asset not in {"gold", "eurusd"} or destination not in {"public", "private", "both"}:
        await query.answer("درخواست نامعتبر است.", show_alert=True)
        return
    snapshot = with_db(lambda db: latest_snapshot(db))
    if not snapshot:
        snapshot = await _market_snapshot_for_display(force=True)
    text = render_outlook(snapshot, asset) if snapshot else "⚠️ داده کافی برای سناریو وجود ندارد."
    await query.answer("در حال انتشار…")
    message_ids, errors = await _publish_market_text(context.bot, text, destination)
    with_db(lambda db: audit(db, query.from_user.id, "market_scenario_publish", f"{asset}:{destination}:{len(message_ids)}"))
    if message_ids:
        warning = f"\n⚠️ خطای بخشی: <code>{esc(', '.join(errors))}</code>" if errors else ""
        await edit(query, f"✅ سناریوی {'طلا' if asset == 'gold' else 'EUR/USD'} منتشر شد.{warning}", [[InlineKeyboardButton("🔙 مرکز اخبار", callback_data="a_market_intel")]])
    else:
        await edit(query, f"❌ انتشار انجام نشد: <code>{esc(', '.join(errors) or 'کانال تنظیم نشده')}</code>", _market_scenario_rows(asset))


def _market_review_rows(briefing_id: int) -> list[list[InlineKeyboardButton]]:
    return [
        [
            InlineKeyboardButton("✅ تأیید و انتشار", callback_data=f"mi_admin_approve:{briefing_id}"),
            InlineKeyboardButton("❌ رد گزارش", callback_data=f"mi_admin_reject:{briefing_id}"),
        ],
        [InlineKeyboardButton("🔄 تولید مجدد", callback_data=f"mi_admin_regenerate:{briefing_id}")],
        [InlineKeyboardButton("🔙 مرکز اخبار", callback_data="a_market_intel")],
    ]


async def _create_market_briefing(*, created_by: str, force: bool) -> dict[str, Any]:
    snapshot = await build_market_snapshot(force=force)
    text = render_morning_brief(snapshot)
    return with_db(lambda db: create_briefing(db, snapshot, text, created_by=created_by))


async def market_admin_generate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MARKET_INTELLIGENCE):
        return
    query = update.callback_query
    await query.answer("در حال دریافت خبرها و داده‌ها…")
    try:
        row = await _create_market_briefing(created_by=str(query.from_user.id), force=True)
        with_db(lambda db: audit(db, query.from_user.id, "market_brief_generate", str(row.get("id"))))
        preview = chunk_text(str(row.get("text") or ""), 3000)[0]
        await edit(query, f"📝 <b>پیش‌نویس گزارش #{row.get('id')}</b>\n\n{preview}", _market_review_rows(int(row["id"])))
    except Exception as exc:
        logger.exception("Could not generate market briefing")
        await edit(query, f"❌ ساخت گزارش انجام نشد: <code>{esc(str(exc)[:300])}</code>", [[InlineKeyboardButton("🔙 بازگشت", callback_data="a_market_intel")]])


async def market_admin_review(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MARKET_INTELLIGENCE):
        return
    query = update.callback_query
    await query.answer()
    briefing_id = int(query.data.split(":", 1)[1])
    row = with_db(lambda db: dict(get_briefing(db, briefing_id) or {}))
    if not row:
        await edit(query, "❌ گزارش موردنظر پیدا نشد.", [[InlineKeyboardButton("🔙 مرکز اخبار", callback_data="a_market_intel")]])
        return
    status = esc(row.get("status") or "—")
    preview = chunk_text(str(row.get("text") or ""), 3000)[0]
    await edit(query, f"📝 <b>گزارش #{briefing_id}</b> — وضعیت: <b>{status}</b>\n\n{preview}", _market_review_rows(briefing_id))


def _market_destination_channels(settings: dict[str, Any]) -> list[int]:
    destination = str(settings.get("destination") or "public")
    channels: list[int] = []
    if destination in {"public", "both"}:
        channels.append(SETTINGS.public_channel_id)
    if destination in {"private", "both"}:
        channels.append(SETTINGS.private_channel_id)
    return [channel_id for channel_id in channels if channel_id]


async def market_admin_approve(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MARKET_INTELLIGENCE):
        return
    query = update.callback_query
    await query.answer("در حال انتشار…")
    briefing_id = int(query.data.split(":", 1)[1])
    row, settings = with_db(
        lambda db: (
            dict(get_briefing(db, briefing_id) or {}),
            dict(ensure_market_intelligence(db).get("settings", {})),
        )
    )
    if not row:
        await edit(query, "❌ گزارش موردنظر پیدا نشد.", [[InlineKeyboardButton("🔙 مرکز اخبار", callback_data="a_market_intel")]])
        return
    if row.get("status") == "published":
        await edit(query, "ℹ️ این گزارش قبلاً منتشر شده است.", [[InlineKeyboardButton("🔙 مرکز اخبار", callback_data="a_market_intel")]])
        return
    message_ids: list[int] = []
    errors: list[str] = []
    for channel_id in _market_destination_channels(settings):
        try:
            for chunk in chunk_text(str(row.get("text") or ""), 3900):
                message = await _telegram_request_with_button_fallback(context.bot.send_message, 
                    chat_id=channel_id,
                    text=chunk,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )
                message_ids.append(int(message.message_id))
        except TelegramError as exc:
            errors.append(f"{channel_id}:{exc.__class__.__name__}")
            logger.warning("Could not publish market briefing %s to %s", briefing_id, channel_id)
    status = "published" if message_ids else "failed"
    with_db(
        lambda db: (
            set_briefing_status(
                db,
                briefing_id,
                status,
                reviewer=query.from_user.id,
                message_ids=message_ids,
                error=",".join(errors),
            ),
            audit(db, query.from_user.id, "market_brief_publish", f"{briefing_id}:{status}"),
        )
    )
    if status == "published":
        warning = f"\n⚠️ خطای بخشی: <code>{esc(', '.join(errors))}</code>" if errors else ""
        await edit(query, f"✅ گزارش #{briefing_id} در کانال منتشر شد.{warning}", [[InlineKeyboardButton("🔙 مرکز اخبار", callback_data="a_market_intel")]])
    else:
        await edit(query, f"❌ انتشار کامل نشد. خطا: <code>{esc(', '.join(errors) or 'unknown')}</code>", _market_review_rows(briefing_id))


async def market_admin_reject(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MARKET_INTELLIGENCE):
        return
    query = update.callback_query
    await query.answer("رد شد")
    briefing_id = int(query.data.split(":", 1)[1])
    try:
        with_db(
            lambda db: (
                set_briefing_status(db, briefing_id, "rejected", reviewer=query.from_user.id),
                audit(db, query.from_user.id, "market_brief_reject", str(briefing_id)),
            )
        )
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await edit(query, f"❌ گزارش #{briefing_id} رد شد و در کانال منتشر نمی‌شود.", [[InlineKeyboardButton("🔙 مرکز اخبار", callback_data="a_market_intel")]])


async def market_admin_regenerate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MARKET_INTELLIGENCE):
        return
    query = update.callback_query
    old_id = int(query.data.split(":", 1)[1])
    await query.answer("در حال تولید مجدد…")
    try:
        row = await _create_market_briefing(created_by=str(query.from_user.id), force=True)
        with_db(
            lambda db: (
                set_briefing_status(db, old_id, "rejected", reviewer=query.from_user.id),
                audit(db, query.from_user.id, "market_brief_regenerate", f"{old_id}->{row.get('id')}"),
            )
        )
        preview = chunk_text(str(row.get("text") or ""), 3000)[0]
        await edit(
            query,
            f"🔄 <b>نسخه جدید گزارش #{row.get('id')}</b>\n\n{preview}",
            _market_review_rows(int(row["id"])),
        )
    except Exception as exc:
        logger.exception("Could not regenerate market briefing")
        await edit(query, f"❌ تولید مجدد ناموفق بود: <code>{esc(str(exc)[:300])}</code>", [[InlineKeyboardButton("🔙 بازگشت", callback_data="a_market_intel")]])


async def market_admin_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MARKET_INTELLIGENCE):
        return
    query = update.callback_query
    key = query.data.split(":", 1)[1]
    if key != "auto_generate":
        await query.answer("گزینه نامعتبر است.", show_alert=True)
        return
    with_db(
        lambda db: update_market_intelligence_settings(
            db,
            auto_generate=not bool(ensure_market_intelligence(db).get("settings", {}).get("auto_generate", True)),
        )
    )
    await query.answer("تنظیم شد")
    root = with_db(lambda db: dict(ensure_market_intelligence(db)))
    await edit(query, _market_admin_panel_text(root), _market_admin_rows(root))


async def market_admin_destination(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MARKET_INTELLIGENCE):
        return
    query = update.callback_query
    order = ["public", "private", "both"]
    current = with_db(lambda db: str(ensure_market_intelligence(db).get("settings", {}).get("destination") or "public"))
    next_value = order[(order.index(current) + 1) % len(order)] if current in order else "public"
    with_db(lambda db: update_market_intelligence_settings(db, destination=next_value))
    await query.answer("مقصد تغییر کرد")
    root = with_db(lambda db: dict(ensure_market_intelligence(db)))
    await edit(query, _market_admin_panel_text(root), _market_admin_rows(root))


async def market_admin_time(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MARKET_INTELLIGENCE):
        return
    query = update.callback_query
    raw = query.data.split(":", 1)[1]
    value = f"{raw[:2]}:{raw[2:]}"
    with_db(lambda db: update_market_intelligence_settings(db, morning_time=value))
    await query.answer(f"زمان روی {value} تنظیم شد")
    root = with_db(lambda db: dict(ensure_market_intelligence(db)))
    await edit(query, _market_admin_panel_text(root), _market_admin_rows(root))


async def market_scenario_performance(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MARKET_INTELLIGENCE):
        return
    query = update.callback_query
    await query.answer()
    stats = scenario_performance(load_db())
    lines = [
        "📐 <b>ارزیابی خارج از نمونه سناریوها</b>",
        "",
        "پیش‌بینی‌ها پس از افق ۲۴ ساعته با قیمت واقعی مقایسه و با Brier Score ارزیابی می‌شوند.",
        "",
    ]
    for asset in ("XAU/USD", "EUR/USD"):
        row = stats.get(asset, {}) if isinstance(stats, dict) else {}
        samples = int(row.get("samples", 0) or 0) if isinstance(row, dict) else 0
        accuracy = row.get("accuracy") if isinstance(row, dict) else None
        brier = row.get("average_brier") if isinstance(row, dict) else None
        lines.append(
            f"<b>{asset}</b> — نمونه: <b>{samples}</b> | "
            f"دقت جهت: <b>{accuracy if accuracy is not None else '—'}٪</b> | "
            f"Brier: <code>{brier if brier is not None else '—'}</code>"
        )
    lines.extend(["", "پس از حداقل ۱۰ نمونه، احتمال‌ها خودکار به سمت عملکرد واقعی کالیبره می‌شوند."])
    await edit(
        query,
        "\n".join(lines),
        [[InlineKeyboardButton("🔄 تازه‌سازی", callback_data="mi_scenario_performance"), InlineKeyboardButton("🔙 مرکز اخبار", callback_data="a_market_intel")]],
    )


async def market_admin_apis(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MARKET_INTELLIGENCE):
        return
    query = update.callback_query
    await query.answer("در حال تست واقعی اتصال‌ها…")
    results = await test_api_connections()
    icons = {"ok": "✅", "empty": "⚠️", "missing": "⚪️", "error": "❌"}
    lines = ["🔌 <b>تست واقعی APIها</b>", ""]
    for row in results:
        lines.append(
            f"{icons.get(str(row.get('status')), '⚠️')} <b>{esc(row.get('name') or 'API')}</b> — {esc(row.get('detail') or '—')}"
        )
    lines.extend(
        [
            "",
            "نام‌های جایگزین Variable نیز پشتیبانی می‌شوند؛ مقدار کلید را بدون فاصله و بدون عبارت KEY= وارد کنید.",
            "تقویم اقتصادی و World Bank بدون کلید کار می‌کنند.",
        ]
    )
    await edit(query, "\n".join(lines), [[InlineKeyboardButton("🔄 تست دوباره", callback_data="mi_admin_apis"), InlineKeyboardButton("🔙 مرکز اخبار", callback_data="a_market_intel")]])


async def _notify_market_briefing_admins(bot, row: dict[str, Any]) -> None:
    preview = chunk_text(str(row.get("text") or ""), 2800)[0]
    text = f"🌅 <b>گزارش صبحگاهی #{row.get('id')} آماده تأیید است</b>\n\n{preview}"
    markup = InlineKeyboardMarkup(_market_review_rows(int(row["id"])))
    for admin_id in _admin_ids_for_permission(PERMISSION_MARKET_INTELLIGENCE):
        try:
            await _telegram_request_with_button_fallback(bot.send_message, admin_id, text, parse_mode=ParseMode.HTML, disable_web_page_preview=True, reply_markup=markup)
        except TelegramError:
            logger.warning("Could not notify market intelligence admin %s", admin_id)


async def market_scenario_evaluation_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    root = load_db().get("market_intelligence", {})
    if not isinstance(root, dict) or not root.get("settings", {}).get("enabled", True):
        return
    snapshot = await build_market_snapshot(force=True)
    with_db(lambda db: save_snapshot(db, snapshot))


async def market_morning_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    local_now = datetime.now(ZoneInfo(SETTINGS.timezone))
    if not with_db(lambda db: morning_generation_due(db, local_now)):
        return
    try:
        row = await _create_market_briefing(created_by="scheduler", force=True)
        await _notify_market_briefing_admins(context.bot, row)
    except Exception:
        logger.exception("Morning market briefing generation failed")


def _user_signal_rows(db: dict[str, Any], user_id: int, page: int) -> tuple[str, list[list[InlineKeyboardButton]]]:
    vip = is_vip(db, user_id)
    signals = user_visible_signals(db, vip=vip)
    cycle = current_signal_cycle(db)
    page_size = 8
    total_pages = max(1, (len(signals) + page_size - 1) // page_size)
    current = max(0, min(int(page), total_pages - 1))
    selected = signals[current * page_size : (current + 1) * page_size]
    lines = [
        "📡 <b>سیگنال‌های کانال</b>",
        f"دوره فعلی: <b>#{int(cycle.get('current_id', 1) or 1)}</b>",
        f"دسترسی: <b>{'عمومی + VIP' if vip else 'کانال عمومی'}</b>",
        "",
    ]
    rows: list[list[InlineKeyboardButton]] = []
    if not selected:
        lines.append("در دوره فعلی هنوز سیگنالی منتشر نشده است.")
    for row in selected:
        signal_id = int(row.get("id", 0) or 0)
        number = signal_display_number(row)
        choice = get_user_signal_choice(db, user_id, signal_id)
        choice_icon = "✅" if choice and choice.get("choice") == "taken" else "🚫" if choice and choice.get("choice") == "skipped" else "▫️"
        status = user_signal_status_text(row)
        lines.append(f"{choice_icon} <b>#{number}</b> | {esc(row.get('symbol'))} | {esc(status)}")
        rows.append(
            [
                InlineKeyboardButton(
                    f"#{number} | {str(row.get('symbol') or '-')} | {status}"[:62],
                    callback_data=f"user_signal_view:{signal_id}",
                )
            ]
        )
    nav: list[InlineKeyboardButton] = []
    if current > 0:
        nav.append(InlineKeyboardButton("◀️ قبلی", callback_data=f"u_signal_portal:{current - 1}"))
    if current < total_pages - 1:
        nav.append(InlineKeyboardButton("بعدی ▶️", callback_data=f"u_signal_portal:{current + 1}"))
    if nav:
        rows.append(nav)
    rows.extend(
        [
            [InlineKeyboardButton("📊 برآیند سیگنال‌ها", callback_data="user_signal_stats"), InlineKeyboardButton("🔄 بروزرسانی", callback_data=f"u_signal_portal:{current}")],
            [InlineKeyboardButton("⭐ واچ‌لیست", callback_data="user_watchlist"), InlineKeyboardButton("📔 ژورنال من", callback_data="user_journal")],
            [InlineKeyboardButton("🔙 مرکز معامله‌گری", callback_data="nav_user:trade")],
        ]
    )
    lines.extend(["", f"صفحه <b>{current + 1}</b> از <b>{total_pages}</b>"])
    return "\n".join(lines), rows


async def user_signal_portal(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    try:
        page = int(query.data.split(":", 1)[1]) if ":" in str(query.data) else 0
    except (TypeError, ValueError):
        page = 0
    db = load_db()
    text, rows = _user_signal_rows(db, query.from_user.id, page)
    await edit(query, text, rows)


def _find_user_visible_signal(db: dict[str, Any], user_id: int, signal_id: int) -> dict[str, Any] | None:
    vip = is_vip(db, user_id)
    return next((row for row in user_visible_signals(db, vip=vip) if int(row.get("id", 0) or 0) == signal_id), None)


def _user_signal_detail_text(db: dict[str, Any], user_id: int, row: dict[str, Any]) -> str:
    signal_id = int(row.get("id", 0) or 0)
    choice = get_user_signal_choice(db, user_id, signal_id)
    choice_text = "✅ سیگنال گرفتم" if choice and choice.get("choice") == "taken" else "🚫 سیگنال نگرفتم" if choice and choice.get("choice") == "skipped" else "هنوز انتخاب نکرده‌اید"
    targets = "\n".join(
        f"{'✅' if index <= int(row.get('highest_target_hit', 0) or 0) else '🎯'} TP{index}: <code>{esc(value)}</code>"
        for index, value in enumerate(row.get("targets", []), start=1)
    )
    history = [item for item in row.get("lifecycle_history", []) if isinstance(item, dict)]
    updates = []
    for item in history[-5:]:
        event = str(item.get("event") or item.get("to") or "open")
        updates.append(f"• {esc(signal_status_label(event))} — {display_dt(item.get('at'))}")
    lines = [
        f"📡 <b>سیگنال #{signal_display_number(row)}</b>",
        f"نماد: <b>{esc(row.get('symbol'))}</b>",
        f"نوع: <b>{esc(str(row.get('side') or '').upper())}</b>",
        f"📍 ورود: <code>{esc(row.get('entry'))}</code>",
        targets,
        f"🛑 حد ضرر: <code>{esc(row.get('stop'))}</code>",
        f"📌 وضعیت فعلی: <b>{esc(user_signal_status_text(row))}</b>",
        f"👤 انتخاب شما: <b>{choice_text}</b>",
    ]
    if row.get("profit_percent") is not None:
        lines.append(f"📈 برآیند ثبت‌شده: <b>{float(row.get('profit_percent', 0) or 0):+.2f}%</b>")
    if updates:
        lines.extend(["", "<b>آخرین بروزرسانی‌ها:</b>", *updates])
    return "\n".join(lines)


def _user_signal_detail_rows(db: dict[str, Any], user_id: int | str, row: dict[str, Any]) -> list[list[InlineKeyboardButton]]:
    signal_id = int(row.get("id", 0) or 0)
    symbol = normalize_market_symbol(str(row.get("symbol") or ""))
    is_watched = any(item.get("symbol") == symbol for item in watchlist_for_user(db, user_id))
    watch_label = "⭐ حذف از واچ‌لیست" if is_watched else "⭐ افزودن به واچ‌لیست"
    return [
        [
            InlineKeyboardButton("✅ سیگنال گرفتم", callback_data=f"user_signal_choice:{signal_id}:taken"),
            InlineKeyboardButton("🚫 سیگنال نگرفتم", callback_data=f"user_signal_choice:{signal_id}:skipped"),
        ],
        [
            InlineKeyboardButton(watch_label, callback_data=f"watchlist_toggle:{symbol}"),
            InlineKeyboardButton("📔 ثبت در ژورنال", callback_data=f"journal_signal:{signal_id}"),
        ],
        [InlineKeyboardButton("📊 برآیند سیگنال‌ها", callback_data="user_signal_stats"), InlineKeyboardButton("🔄 بروزرسانی", callback_data=f"user_signal_view:{signal_id}")],
        [InlineKeyboardButton("⭐ واچ‌لیست", callback_data="user_watchlist"), InlineKeyboardButton("🔙 فهرست سیگنال‌ها", callback_data="u_signal_portal:0")],
        [InlineKeyboardButton("↩️ مرکز معامله‌گری", callback_data="nav_user:trade"), InlineKeyboardButton("🏠 خانه", callback_data="home")],
    ]


async def user_signal_view(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    signal_id = int(query.data.split(":", 1)[1])
    db = load_db()
    row = _find_user_visible_signal(db, query.from_user.id, signal_id)
    if not row:
        await edit(query, "❌ این سیگنال در دوره فعلی یا سطح دسترسی شما موجود نیست.", [[InlineKeyboardButton("🔙 فهرست", callback_data="u_signal_portal:0")]])
        return
    await edit(query, _user_signal_detail_text(db, query.from_user.id, row), _user_signal_detail_rows(db, query.from_user.id, row))


async def user_signal_choice_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    _, signal_id_text, choice = query.data.split(":", 2)
    signal_id = int(signal_id_text)
    db = load_db()
    row = _find_user_visible_signal(db, query.from_user.id, signal_id)
    if not row:
        await query.answer("سیگنال در دسترس نیست.", show_alert=True)
        return
    with_db(lambda current: set_user_signal_choice(current, query.from_user.id, signal_id, choice))
    with_db(
        lambda current: record_user_activity(
            current,
            query.from_user.id,
            "signal_taken" if choice == "taken" else "signal_skipped",
            source="signal_portal",
            detail=f"#{signal_display_number(row)} {row.get('symbol')}",
            metadata={"signal_id": signal_id, "display_number": signal_display_number(row), "choice": choice},
        )
    )
    if choice == "taken":
        try:
            if bool(control_module_state(load_db(), "journal").get("auto_from_signal", True)):
                with_db(lambda current: ensure_signal_journal_entry(current, query.from_user.id, row))
        except ValueError:
            logger.info("Automatic journal entry skipped for user %s", query.from_user.id)
    await query.answer("انتخاب شما ثبت شد ✅", show_alert=True)
    refreshed = load_db()
    current_row = _find_user_visible_signal(refreshed, query.from_user.id, signal_id)
    await edit(query, _user_signal_detail_text(refreshed, query.from_user.id, current_row or row), _user_signal_detail_rows(refreshed, query.from_user.id, current_row or row))


async def user_signal_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    db = load_db()
    stats = signal_portal_stats(db, query.from_user.id, vip=is_vip(db, query.from_user.id))
    text = (
        f"📊 <b>برآیند سیگنال‌های دوره #{stats['cycle_id']}</b>\n\n"
        f"کل سیگنال‌های قابل مشاهده: <b>{stats['total']}</b>\n"
        f"🏆 برد کامل: <b>{stats['full_win']}</b>\n"
        f"✅ برد جزئی: <b>{stats['partial_win']}</b>\n"
        f"🟦 ریسک‌فری: <b>{stats['breakeven']}</b>\n"
        f"🛑 زیان: <b>{stats['loss']}</b>\n"
        f"🚫 بدون ورود: <b>{stats['no_entry']}</b>\n"
        f"❌ لغوشده: <b>{stats['cancelled']}</b>\n"
        f"⏳ باز: <b>{stats['open']}</b>\n\n"
        f"👤 <b>برآیند انتخاب‌های شما</b>\n"
        f"گرفته‌اید: <b>{stats['taken']}</b> | نگرفته‌اید: <b>{stats['skipped']}</b>\n"
        f"برد: <b>{stats['taken_wins']}</b> | زیان: <b>{stats['taken_losses']}</b> | ریسک‌فری: <b>{stats['taken_breakeven']}</b>\n"
        f"در انتظار نتیجه: <b>{stats['taken_open']}</b>\n"
        f"نرخ برد معاملات تعیین‌تکلیف‌شده شما: <b>{stats['taken_win_rate']:.1f}%</b>\n"
        f"مجموع سود/زیان ثبت‌شده برای سیگنال‌های گرفته‌شده: <b>{stats['taken_profit_sum']:+.2f}%</b>"
    )
    await edit(query, text, [
        [InlineKeyboardButton("🔄 بروزرسانی", callback_data="user_signal_stats"), InlineKeyboardButton("🔙 سیگنال‌ها", callback_data="u_signal_portal:0")],
        [InlineKeyboardButton("↩️ مرکز معامله‌گری", callback_data="nav_user:trade"), InlineKeyboardButton("🏠 خانه", callback_data="home")],
    ])


def _journal_entry_line(row: dict[str, Any]) -> str:
    pnl = row.get("pnl_percent")
    pnl_text = "باز" if pnl is None else f"{float(pnl):+.2f}٪"
    return f"#{int(row.get('id', 0) or 0)} | {esc(row.get('symbol') or '-')} | {esc(row.get('side') or '-')} | <b>{pnl_text}</b>"


async def _watchlist_price_map(rows_data: list[dict[str, Any]]) -> dict[str, float | None]:
    symbols = [str(item.get("symbol") or "") for item in rows_data[:12]]
    if not symbols:
        return {}
    results = await asyncio.gather(*(fetch_price(symbol) for symbol in symbols), return_exceptions=True)
    price_map: dict[str, float | None] = {}
    for symbol, result in zip(symbols, results, strict=True):
        price_map[symbol] = None if isinstance(result, Exception) else float(result)
    return price_map


def _watchlist_suggestion_rows(db: dict[str, Any], user_id: int | str) -> list[list[InlineKeyboardButton]]:
    watched = {str(item.get("symbol") or "") for item in watchlist_for_user(db, user_id)}
    suggestions: list[str] = []
    for row in user_visible_signals(db, vip=is_vip(db, user_id)):
        symbol = normalize_market_symbol(str(row.get("symbol") or ""))
        if symbol and symbol not in watched and symbol not in suggestions:
            suggestions.append(symbol)
        if len(suggestions) >= 4:
            break
    rows: list[list[InlineKeyboardButton]] = []
    if suggestions:
        chunk: list[InlineKeyboardButton] = []
        for symbol in suggestions:
            chunk.append(InlineKeyboardButton(f"➕ {symbol}", callback_data=f"watchlist_toggle:{symbol}"))
            if len(chunk) == 2:
                rows.append(chunk)
                chunk = []
        if chunk:
            rows.append(chunk)
    return rows


async def _render_user_watchlist(query: Any) -> None:
    db = load_db()
    rows_data = watchlist_for_user(db, query.from_user.id)
    price_map = await _watchlist_price_map(rows_data)
    lines = ["⭐ <b>واچ‌لیست من</b>", ""]
    lines.append(f"تعداد نمادها: <b>{len(rows_data)}</b>")
    if rows_data:
        alerts_on = sum(1 for item in rows_data if item.get("alerts_enabled", True))
        lines.append(f"اعلان فعال: <b>{alerts_on}</b> | اعلان خاموش: <b>{len(rows_data) - alerts_on}</b>")
        lines.append("")
    rows: list[list[InlineKeyboardButton]] = []
    for item in rows_data:
        symbol = str(item.get("symbol") or "")
        alerts_enabled = bool(item.get("alerts_enabled", True))
        price = price_map.get(symbol)
        price_text = f" | قیمت: <code>{price:,.5f}</code>" if isinstance(price, float) else " | قیمت: <i>در دسترس نیست</i>"
        lines.append(f"• <b>{esc(symbol)}</b> | اعلان: <b>{'روشن' if alerts_enabled else 'خاموش'}</b>{price_text}")
        rows.append([
            InlineKeyboardButton("🔔 خاموش" if alerts_enabled else "🔕 روشن", callback_data=f"watchlist_alert:{symbol}"),
            InlineKeyboardButton(f"🗑 حذف {symbol}", callback_data=f"watchlist_toggle:{symbol}"),
        ])
    if not rows_data:
        lines.extend([
            "هنوز نمادی اضافه نکرده‌اید.",
            "از صفحه هر سیگنال می‌توانید نماد را به واچ‌لیست اضافه کنید یا از پیشنهادهای زیر استفاده کنید.",
        ])
    suggestion_rows = _watchlist_suggestion_rows(db, query.from_user.id)
    if suggestion_rows:
        lines.extend(["", "<b>پیشنهاد سریع برای افزودن:</b>"])
        rows.extend(suggestion_rows)
    if rows_data:
        rows.append([InlineKeyboardButton("🧹 پاک‌کردن کامل", callback_data="watchlist_clear"), InlineKeyboardButton("🔄 بروزرسانی", callback_data="user_watchlist")])
    else:
        rows.append([InlineKeyboardButton("🔄 بروزرسانی", callback_data="user_watchlist")])
    rows.append([InlineKeyboardButton("📔 ژورنال من", callback_data="user_journal"), InlineKeyboardButton("📡 سیگنال‌های من", callback_data="u_signal_portal:0")])
    rows.append([InlineKeyboardButton("🔙 مرکز معامله‌گری", callback_data="nav_user:trade")])
    await edit(query, "\n".join(lines)[:3900], rows)


async def user_watchlist(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    await _render_user_watchlist(query)


async def watchlist_toggle_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    symbol = str(query.data or "").split(":", 1)[1]
    try:
        added, _ = with_db(lambda db: toggle_watchlist_symbol(db, query.from_user.id, symbol))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await query.answer("به واچ‌لیست اضافه شد ⭐" if added else "از واچ‌لیست حذف شد")
    await _render_user_watchlist(query)


async def watchlist_alert_toggle_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    symbol = str(query.data or "").split(":", 1)[1]
    db = load_db()
    rows = watchlist_for_user(db, query.from_user.id)
    item = next((row for row in rows if str(row.get("symbol") or "") == normalize_market_symbol(symbol)), None)
    if not item:
        await query.answer("نماد در واچ‌لیست نیست", show_alert=True)
        return
    updated = with_db(lambda current: set_watchlist_alerts(current, query.from_user.id, symbol, not bool(item.get("alerts_enabled", True))))
    await query.answer("اعلان این نماد روشن شد" if updated.get("alerts_enabled") else "اعلان این نماد خاموش شد")
    await _render_user_watchlist(query)


async def watchlist_clear_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    count = with_db(lambda db: clear_watchlist(db, query.from_user.id))
    await query.answer(f"{count} نماد حذف شد", show_alert=True)
    await _render_user_watchlist(query)


async def journal_signal_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    signal_id = int(str(query.data or "").split(":", 1)[1])
    db = load_db()
    row = _find_user_visible_signal(db, query.from_user.id, signal_id)
    if not row:
        await query.answer("سیگنال در دسترس نیست", show_alert=True)
        return
    try:
        entry = with_db(lambda current: ensure_signal_journal_entry(current, query.from_user.id, row))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await query.answer(f"در ژورنال ثبت شد؛ رکورد #{entry['id']}", show_alert=True)
    refreshed = load_db()
    current_row = _find_user_visible_signal(refreshed, query.from_user.id, signal_id) or row
    await edit(query, _user_signal_detail_text(refreshed, query.from_user.id, current_row), _user_signal_detail_rows(refreshed, query.from_user.id, current_row))


def _render_user_journal_screen(db: dict[str, Any], user_id: int | str) -> tuple[str, list[list[InlineKeyboardButton]]]:
    entries = journal_entries(db, user_id, limit=30)
    stats = journal_stats(db, user_id)
    lines = [
        "📔 <b>ژورنال معاملاتی من</b>",
        "",
        f"کل: <b>{stats['total']}</b> | باز: <b>{stats['open']}</b> | بسته: <b>{stats['closed']}</b>",
        f"برد: <b>{stats['wins']}</b> | باخت: <b>{stats['losses']}</b> | نرخ برد: <b>{stats['win_rate']:.1f}٪</b>",
        f"مجموع P/L: <b>{stats['pnl_sum']:+.2f}٪</b> | شاخص سرمایه: <b>{stats['equity_index']:.2f}</b>",
        f"افت بیشینه: <b>{stats['max_drawdown']:.2f}٪</b>",
        "",
    ]
    rows: list[list[InlineKeyboardButton]] = []
    for item in entries:
        status = "باز" if item.get("status") == "open" else "بسته" if item.get("status") == "closed" else "لغو"
        lines.append("• " + _journal_entry_line(item) + f" | وضعیت: <b>{status}</b>")
        if item.get("note"):
            lines.append(f"  └ یادداشت: <i>{esc(str(item.get('note'))[:120])}</i>")
        buttons: list[InlineKeyboardButton] = []
        if item.get("status") == "open":
            buttons.append(InlineKeyboardButton(f"📈 ثبت نتیجه #{item['id']}", callback_data=f"journal_result:{item['id']}"))
        buttons.append(InlineKeyboardButton("🗑 حذف", callback_data=f"journal_delete:{item['id']}"))
        rows.append(buttons)
    if not entries:
        lines.append("رکوردی ندارید. با انتخاب «سیگنال گرفتم» یا دکمه ثبت در ژورنال، معامله اضافه می‌شود.")
    if bool(control_module_state(db, "journal").get("export", True)) and entries:
        rows.append([InlineKeyboardButton("📦 خروجی CSV", callback_data="journal_export"), InlineKeyboardButton("🔄 بروزرسانی", callback_data="user_journal")])
    else:
        rows.append([InlineKeyboardButton("🔄 بروزرسانی", callback_data="user_journal")])
    rows.append([InlineKeyboardButton("⭐ واچ‌لیست", callback_data="user_watchlist"), InlineKeyboardButton("📡 سیگنال‌ها", callback_data="u_signal_portal:0")])
    rows.append([InlineKeyboardButton("🔙 مرکز معامله‌گری", callback_data="nav_user:trade")])
    return "\n".join(lines)[:3900], rows


async def user_journal(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    db = load_db()
    text, rows = _render_user_journal_screen(db, query.from_user.id)
    await edit(query, text, rows)


async def journal_result_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    entry_id = int(str(query.data or "").split(":", 1)[1])
    if not any(int(row.get("id", 0) or 0) == entry_id for row in journal_entries(load_db(), query.from_user.id, limit=5000)):
        await query.answer("رکورد پیدا نشد", show_alert=True)
        return ConversationHandler.END
    await query.answer()
    context.user_data["journal_result_id"] = entry_id
    await edit(
        query,
        "📈 نتیجه را با قالب زیر بفرستید:\n<code>درصد سود/زیان | قیمت خروج | مبلغ سود/زیان | یادداشت</code>\n\n"
        "برای فیلدهای نامشخص از <code>-</code> استفاده کنید. مثال: <code>2.4 | 2350.5 | 120 | خروج در تارگت دوم</code>",
        [[InlineKeyboardButton("❌ انصراف", callback_data="user_journal")]],
    )
    return JOURNAL_RESULT_INPUT


async def journal_result_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    parts = [part.strip() for part in (update.effective_message.text or "").split("|", 3)]
    if len(parts) != 4:
        await reply(update, "❌ قالب باید چهار بخش داشته باشد.")
        return JOURNAL_RESULT_INPUT
    try:
        pnl = float(parts[0].replace(",", ""))
        exit_price = None if parts[1] in {"", "-"} else float(parts[1].replace(",", ""))
        pnl_amount = None if parts[2] in {"", "-"} else float(parts[2].replace(",", ""))
        entry_id = int(context.user_data["journal_result_id"])
        row = with_db(lambda db: update_journal_result(
            db, update.effective_user.id, entry_id, pnl_percent=pnl, exit_price=exit_price, pnl_amount=pnl_amount, note=parts[3]
        ))
    except (ValueError, KeyError) as exc:
        await reply(update, f"❌ {esc(exc)}")
        return JOURNAL_RESULT_INPUT
    context.user_data.pop("journal_result_id", None)
    await reply(update, f"✅ نتیجه رکورد #{row['id']} ثبت شد: <b>{float(row['pnl_percent']):+.2f}٪</b>", [[InlineKeyboardButton("📔 بازگشت به ژورنال", callback_data="user_journal")]])
    return ConversationHandler.END


async def journal_delete_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    entry_id = int(str(query.data or "").split(":", 1)[1])
    deleted = with_db(lambda db: delete_journal_entry(db, query.from_user.id, entry_id))
    await query.answer("حذف شد" if deleted else "رکورد پیدا نشد", show_alert=not deleted)
    db = load_db()
    text, rows = _render_user_journal_screen(db, query.from_user.id)
    await edit(query, text, rows)


async def journal_export_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer("در حال ساخت خروجی…")
    payload = journal_csv(load_db(), query.from_user.id)
    file_obj = io.BytesIO(payload)
    file_obj.name = f"trade-journal-{query.from_user.id}.csv"
    await query.message.reply_document(file_obj, caption="📔 خروجی ژورنال معاملاتی شما")



async def admin_signal_cycle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SIGNALS):
        return
    query = update.callback_query
    await query.answer()
    db = load_db()
    cycle = current_signal_cycle(db)
    active = len([row for row in db.get("signals", []) if isinstance(row, dict)])
    pending = len([row for row in db.get("scheduled_signals", []) if isinstance(row, dict) and row.get("status") in {"pending", "retry"}])
    archived = len([row for row in db.get("signal_archive", []) if isinstance(row, dict)])
    text = (
        "🔁 <b>مدیریت دوره شماره‌گذاری سیگنال</b>\n\n"
        f"دوره فعلی: <b>#{int(cycle.get('current_id', 1) or 1)}</b>\n"
        f"شماره سیگنال بعدی: <b>#{int(cycle.get('next_number', 1) or 1)}</b>\n"
        f"سیگنال‌های دوره فعلی: <b>{active}</b>\n"
        f"ارسال‌های زمان‌بندی‌شده: <b>{pending}</b>\n"
        f"سیگنال‌های آرشیوشده: <b>{archived}</b>\n\n"
        "با شروع دوره جدید، تمام سیگنال‌های فعلی در دیتابیس آرشیو و از دسترسی کاربران دوره فعلی حذف می‌شوند؛ شماره سیگنال بعدی از #1 شروع خواهد شد."
    )
    rows = [
        [InlineKeyboardButton("⚠️ شروع دوره جدید", callback_data="a_signal_cycle_confirm")],
        [InlineKeyboardButton("🔙 پنل ادمین", callback_data="admin_home")],
    ]
    await edit(query, text, rows)


async def admin_signal_cycle_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SIGNALS):
        return
    query = update.callback_query
    await query.answer()
    await edit(
        query,
        "⚠️ <b>تأیید نهایی شروع دوره جدید</b>\n\nاین عملیات سیگنال‌های فعلی را پاک نمی‌کند؛ آن‌ها را در آرشیو دیتابیس نگه می‌دارد، اما فهرست کاربران و شماره‌گذاری جاری از نو شروع می‌شود.",
        [
            [InlineKeyboardButton("✅ بله؛ آرشیو و شروع از #1", callback_data="a_signal_cycle_reset")],
            [InlineKeyboardButton("❌ انصراف", callback_data="a_signal_cycle")],
        ],
    )


async def admin_signal_cycle_reset(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SIGNALS):
        return
    query = update.callback_query
    await query.answer("در حال شروع دوره جدید…")
    result = with_db(lambda db: reset_signal_cycle(db, query.from_user.id))
    with_db(
        lambda db: audit(
            db,
            query.from_user.id,
            "signal_cycle_reset",
            f"{result['old_cycle_id']}->{result['new_cycle_id']}:{result['archived_signals']}",
        )
    )
    await _sync_smart_pin(context.bot)
    await edit(
        query,
        "✅ <b>دوره جدید سیگنال شروع شد</b>\n\n"
        f"دوره قبلی: <b>#{result['old_cycle_id']}</b>\n"
        f"دوره جدید: <b>#{result['new_cycle_id']}</b>\n"
        f"سیگنال‌های آرشیوشده: <b>{result['archived_signals']}</b>\n"
        f"زمان‌بندی‌های لغوشده: <b>{result['cancelled_schedules']}</b>\n"
        "شماره سیگنال بعدی: <b>#1</b>",
        [[InlineKeyboardButton("📡 ساخت سیگنال جدید", callback_data="a_signal"), InlineKeyboardButton("🔙 پنل", callback_data="admin_home")]],
    )



def _alert_value_text(alert: dict[str, Any]) -> str:
    condition = str(alert.get("condition") or "")
    target = float(alert.get("target_price", 0) or 0)
    if condition == "above":
        relation = "≥"
    elif condition == "below":
        relation = "≤"
    elif condition == "up_pct":
        return f"افزایش ≥ {target:g}٪"
    elif condition == "down_pct":
        return f"کاهش ≥ {target:g}٪"
    else:
        relation = "نزدیک"
    digits = 0 if str(alert.get("asset")) in ALERT_LOCAL_ASSETS else 5
    return f"{relation} {target:,.{digits}f}"


async def _fetch_alert_asset_price(asset: str) -> float:
    if asset in ALERT_LOCAL_ASSETS:
        snapshot = await fetch_iran_market_snapshot()
        return {"dollar": snapshot.dollar.price, "tether": snapshot.tether.price, "gold18": snapshot.gold18.price}[asset]
    return await fetch_price(asset)


async def price_alerts_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    rows = [
        [InlineKeyboardButton("➕ هشدار جدید", callback_data="price_alert_new")],
        [
            InlineKeyboardButton("📋 هشدارهای من", callback_data="price_alert_list"),
            InlineKeyboardButton("🕘 تاریخچه", callback_data="price_alert_history"),
        ],
        back("u_price")[0],
    ]
    await edit(
        query,
        "🔔 <b>هشدار قیمت شخصی</b>\nهشدار عددی، درصدی، نزدیک‌شدن و تکرارشونده برای بازار ایران، فارکس، رمزارز و شاخص‌ها.",
        rows,
    )
    return ConversationHandler.END


async def price_alert_new(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    rows = [
        [InlineKeyboardButton("💵 دلار آزاد", callback_data="pa_asset:dollar"), InlineKeyboardButton("🪙 تتر", callback_data="pa_asset:tether")],
        [InlineKeyboardButton("🥇 طلای ۱۸ عیار", callback_data="pa_asset:gold18"), InlineKeyboardButton("🌍 XAUUSD", callback_data="pa_asset:XAUUSD")],
        [InlineKeyboardButton("🇪🇺 EURUSD", callback_data="pa_asset:EURUSD"), InlineKeyboardButton("🇬🇧 GBPUSD", callback_data="pa_asset:GBPUSD")],
        [InlineKeyboardButton("🇯🇵 USDJPY", callback_data="pa_asset:USDJPY"), InlineKeyboardButton("₿ BTCUSD", callback_data="pa_asset:BTCUSD")],
        [InlineKeyboardButton("Ξ ETHUSD", callback_data="pa_asset:ETHUSD"), InlineKeyboardButton("📈 US100", callback_data="pa_asset:US100")],
        back("price_alerts")[0],
    ]
    await edit(query, "دارایی موردنظر را انتخاب کنید:", rows)
    return PRICE_ALERT_ASSET


async def price_alert_asset(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    asset = query.data.split(":", 1)[1]
    if asset not in ALERT_ASSETS:
        await query.answer("دارایی نامعتبر است", show_alert=True)
        return ConversationHandler.END
    await query.answer()
    context.user_data["price_alert"] = {"asset": asset}
    settings = control_module_state(load_db(), "alerts")
    rows: list[list[InlineKeyboardButton]] = [[
        InlineKeyboardButton("یک‌بار ≥", callback_data="pa_cond:above:once"),
        InlineKeyboardButton("یک‌بار ≤", callback_data="pa_cond:below:once"),
    ]]
    if bool(settings.get("recurring", True)):
        rows.append([
            InlineKeyboardButton("تکراری ≥", callback_data="pa_cond:above:repeat"),
            InlineKeyboardButton("تکراری ≤", callback_data="pa_cond:below:repeat"),
        ])
    if bool(settings.get("percent_change", True)):
        rows.append([
            InlineKeyboardButton("📈 رشد درصدی", callback_data="pa_cond:up_pct:once"),
            InlineKeyboardButton("📉 افت درصدی", callback_data="pa_cond:down_pct:once"),
        ])
    if bool(settings.get("proximity", True)):
        rows.append([InlineKeyboardButton("🎯 نزدیک‌شدن به قیمت", callback_data="pa_cond:proximity:once")])
    rows.append(back("price_alerts")[0])
    await edit(query, f"شرط هشدار برای <b>{ALERT_ASSETS[asset]}</b> را انتخاب کنید:", rows)
    return PRICE_ALERT_CONDITION


async def price_alert_condition(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    parts = str(query.data or "").split(":")
    if len(parts) != 3:
        await query.answer("شرط نامعتبر است", show_alert=True)
        return ConversationHandler.END
    _, condition, mode = parts
    data = context.user_data.setdefault("price_alert", {})
    data["condition"] = condition
    data["recurring"] = mode == "repeat"
    await query.answer()
    if condition in {"up_pct", "down_pct"}:
        prompt = "درصد تغییر را وارد کنید؛ مثال: <code>2.5</code>"
    else:
        unit = "تومان" if data.get("asset") in ALERT_LOCAL_ASSETS else "قیمت بازار"
        prompt = f"مقدار هدف را به {unit} وارد کنید؛ مثال: <code>85000</code>"
    await edit(query, prompt, back("price_alerts"))
    return PRICE_ALERT_VALUE


async def price_alert_value(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    raw = (update.effective_message.text or "").replace(",", "").strip()
    try:
        target = float(raw)
        data = context.user_data.get("price_alert") or {}
        baseline = None
        if data.get("condition") in {"up_pct", "down_pct"}:
            baseline = await _fetch_alert_asset_price(str(data["asset"]))
        alert = with_db(lambda db: create_price_alert(
            db,
            update.effective_user.id,
            data["asset"],
            data["condition"],
            target,
            recurring=bool(data.get("recurring")),
            baseline_price=baseline,
        ))
    except (ValueError, KeyError) as exc:
        await reply(update, f"❌ {esc(exc)}")
        return PRICE_ALERT_VALUE
    except Exception:
        logger.exception("Could not initialize percent price alert")
        await reply(update, "❌ دریافت قیمت مبنا ممکن نشد؛ دوباره تلاش کنید.")
        return PRICE_ALERT_VALUE
    context.user_data.pop("price_alert", None)
    repeat_text = "تکرارشونده" if alert.get("recurring") else "یک‌بار"
    await reply(
        update,
        f"✅ هشدار {repeat_text} ثبت شد.\n{ALERT_ASSETS[alert['asset']]} | <b>{_alert_value_text(alert)}</b>",
        back("price_alerts"),
    )
    return ConversationHandler.END


async def _render_price_alert_list(query: Any) -> None:
    alerts = user_price_alerts(load_db(), query.from_user.id, active_only=True)
    lines = ["📋 <b>هشدارهای فعال من</b>"]
    rows: list[list[InlineKeyboardButton]] = []
    for row in alerts[:50]:
        repeat = " 🔁" if row.get("recurring") else ""
        lines.append(f"• #{row['id']} | {ALERT_ASSETS.get(row.get('asset'), row.get('asset'))} | {_alert_value_text(row)}{repeat}")
        rows.append([
            InlineKeyboardButton(f"⏯ #{row['id']}", callback_data=f"pa_toggle:{row['id']}"),
            InlineKeyboardButton(f"🗑 حذف #{row['id']}", callback_data=f"pa_delete:{row['id']}"),
        ])
    if not alerts:
        lines.append("هشدار فعالی ندارید.")
    rows.append(back("price_alerts")[0])
    await edit(query, "\n".join(lines), rows)


async def price_alert_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    await _render_price_alert_list(query)


async def price_alert_delete(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    alert_id = int(query.data.split(":", 1)[1])
    ok = with_db(lambda db: delete_price_alert(db, query.from_user.id, alert_id))
    await query.answer("حذف شد" if ok else "هشدار پیدا نشد", show_alert=not ok)
    await _render_price_alert_list(query)


async def price_alert_toggle_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    alert_id = int(query.data.split(":", 1)[1])
    try:
        alert = with_db(lambda db: toggle_price_alert(db, query.from_user.id, alert_id))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await query.answer("فعال شد" if alert.get("status") == "active" else "غیرفعال شد")
    await _render_price_alert_list(query)


async def price_alert_history_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    rows_data = price_alert_history(load_db(), query.from_user.id, limit=30)
    lines = ["🕘 <b>تاریخچه هشدارهای فعال‌شده</b>"]
    for row in rows_data:
        asset = ALERT_ASSETS.get(str(row.get("asset")), str(row.get("asset")))
        lines.append(f"• {asset} | {_alert_value_text(row)} | قیمت: <code>{float(row.get('trigger_price', 0) or 0):,.5f}</code>")
    if not rows_data:
        lines.append("هنوز هشداری فعال نشده است.")
    await edit(query, "\n".join(lines), back("price_alerts"))


async def check_price_alerts_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    db = load_db()
    active_rows = [row for row in db.get("price_alerts", []) if isinstance(row, dict) and row.get("status") == "active"]
    if not active_rows:
        return
    allowed_users = {str(row.get("user_id")) for row in active_rows if notification_allowed(db, str(row.get("user_id")), "alerts")}
    if not allowed_users:
        return
    assets = {str(row.get("asset")) for row in active_rows if str(row.get("user_id")) in allowed_users}
    prices: dict[str, float] = {}
    try:
        if assets & ALERT_LOCAL_ASSETS:
            snapshot = await fetch_iran_market_snapshot()
            local_prices = {"dollar": snapshot.dollar.price, "tether": snapshot.tether.price, "gold18": snapshot.gold18.price}
            prices.update({key: value for key, value in local_prices.items() if key in assets})
        remote_assets = sorted(assets - ALERT_LOCAL_ASSETS)
        if remote_assets:
            results = await asyncio.gather(*(fetch_price(asset) for asset in remote_assets), return_exceptions=True)
            for asset, result in zip(remote_assets, results, strict=True):
                if isinstance(result, Exception):
                    logger.warning("Price alert provider failed for %s: %s", asset, result)
                else:
                    prices[asset] = float(result)
        rows = with_db(lambda database: triggered_price_alerts(database, prices, allowed_user_ids=allowed_users))
    except Exception:
        logger.exception("Price alert check failed")
        return
    for row in rows:
        try:
            await _telegram_request_with_button_fallback(
                context.bot.send_message,
                int(row["user_id"]),
                f"🔔 <b>هشدار قیمت فعال شد</b>\n{ALERT_ASSETS.get(row.get('asset'), row.get('asset'))}\nشرط: <b>{_alert_value_text(row)}</b>\nقیمت فعلی: <code>{float(row.get('trigger_price',0)):,.5f}</code>",
                parse_mode=ParseMode.HTML,
            )
        except TelegramError:
            logger.warning("Could not deliver price alert %s", row.get("id"))
            def restore(database: dict[str, Any], alert_id: int = int(row.get("id", 0) or 0)) -> None:
                for item in database.get("price_alerts", []):
                    if isinstance(item, dict) and int(item.get("id", 0) or 0) == alert_id:
                        if not item.get("recurring"):
                            item["status"] = "active"
                        item["triggered_at"] = None
                        item.pop("trigger_price", None)
                        break
            with_db(restore)


async def usdt_convert_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    await edit(query, "🪙 مقدار تتر را وارد کنید؛ مثال: <code>125.5</code>", back("u_price"))
    return USDT_CONVERT_AMOUNT


async def usdt_convert_amount(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    raw = (update.effective_message.text or "").replace(",", "").strip()
    try:
        amount = float(raw)
        if amount <= 0 or amount > 1_000_000_000:
            raise ValueError("مقدار تتر نامعتبر است")
        snapshot = await fetch_iran_market_snapshot()
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return USDT_CONVERT_AMOUNT
    except Exception:
        logger.exception("USDT converter failed")
        await reply(update, "❌ دریافت قیمت تتر ممکن نشد؛ کمی بعد دوباره تلاش کنید.", back("u_price"))
        return ConversationHandler.END
    toman = amount * snapshot.tether.price
    await reply(
        update,
        f"🪙 <b>{amount:,.4f} USDT</b>\n≈ <b>{toman:,.0f} تومان</b>\n\nقیمت هر تتر: <code>{snapshot.tether.price:,.0f}</code> تومان\nمنبع: {esc(snapshot.tether.source)}",
        [[InlineKeyboardButton("🔁 تبدیل دوباره", callback_data="usdt_convert"), InlineKeyboardButton("🔙 بازار", callback_data="u_price")]],
    )
    return ConversationHandler.END


async def feature_gate_guard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    user = update.effective_user
    if not query or not user or _is_any_admin(user.id):
        return
    module_key = feature_for_callback(str(query.data or ""))
    if not module_key:
        return
    db = load_db()
    if is_module_enabled(db, module_key):
        return
    module = CONTROL_MODULES.get(module_key)
    label = module.label if module else "این بخش"
    await query.answer(f"{label} موقتاً توسط مدیریت غیرفعال شده است.", show_alert=True)
    raise ApplicationHandlerStop


async def _render_account_notifications(query: Any) -> None:
    pref = with_db(lambda database: notification_preferences(database, query.from_user.id))
    rows: list[list[InlineKeyboardButton]] = []
    for key, label in NOTIFICATION_KEYS:
        enabled = bool(pref.get(key, True))
        rows.append([InlineKeyboardButton(f"{'✅' if enabled else '⛔️'} {label}", callback_data=f"notification_toggle:{key}")])
    quiet = bool(pref.get("quiet_enabled", True))
    rows.extend([
        [InlineKeyboardButton(f"{'✅' if quiet else '⛔️'} ساعات سکوت", callback_data="notification_toggle:quiet_enabled")],
        [
            InlineKeyboardButton("🌙 ۲۳ تا ۷", callback_data="notification_quiet:23_07"),
            InlineKeyboardButton("🌙 ۲۲ تا ۸", callback_data="notification_quiet:22_08"),
            InlineKeyboardButton("بدون سکوت", callback_data="notification_quiet:off"),
        ],
        [
            InlineKeyboardButton("🇮🇷 تهران", callback_data="notification_tz:tehran"),
            InlineKeyboardButton("🇦🇿 باکو", callback_data="notification_tz:baku"),
            InlineKeyboardButton("🌐 UTC", callback_data="notification_tz:utc"),
        ],
        [
            InlineKeyboardButton("⏸ توقف ۸ ساعته", callback_data="notification_pause:8"),
            InlineKeyboardButton("⏸ توقف ۲۴ ساعته", callback_data="notification_pause:24"),
        ],
        [InlineKeyboardButton("▶️ لغو توقف", callback_data="notification_pause:0")],
        *_account_back(),
    ])
    paused = pref.get("paused_until") or "ندارد"
    text = (
        "🔔 <b>مرکز اعلان‌های من</b>\n\n"
        "نوع اعلان‌هایی را که می‌خواهید دریافت کنید مشخص کنید.\n\n"
        f"منطقه زمانی: <code>{esc(pref.get('timezone'))}</code>\n"
        f"ساعات سکوت: <code>{esc(pref.get('quiet_start'))}</code> تا <code>{esc(pref.get('quiet_end'))}</code>\n"
        f"توقف موقت تا: <code>{esc(paused)}</code>"
    )
    await edit(query, text, rows)


async def account_notifications(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    await _render_account_notifications(query)


async def notification_toggle_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    key = str(query.data or "").split(":", 1)[1]
    try:
        enabled = with_db(lambda db: toggle_notification(db, query.from_user.id, key))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await query.answer("اعلان فعال شد" if enabled else "اعلان غیرفعال شد", show_alert=False)
    await _render_account_notifications(query)


async def notification_pause_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    try:
        hours = int(str(query.data or "").split(":", 1)[1])
    except ValueError:
        await query.answer("زمان نامعتبر است", show_alert=True)
        return
    paused_until = with_db(lambda db: pause_notifications(db, query.from_user.id, hours))
    await query.answer("اعلان‌ها موقتاً متوقف شد" if paused_until else "توقف اعلان‌ها لغو شد", show_alert=False)
    await _render_account_notifications(query)


async def notification_timezone_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    slug = str(query.data or "").split(":", 1)[1]
    zones = {"tehran": "Asia/Tehran", "baku": "Asia/Baku", "utc": "UTC"}
    timezone_name = zones.get(slug)
    if not timezone_name:
        await query.answer("منطقه زمانی نامعتبر است", show_alert=True)
        return
    try:
        with_db(lambda db: set_notification_timezone(db, query.from_user.id, timezone_name))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await query.answer("منطقه زمانی ذخیره شد")
    await _render_account_notifications(query)


async def notification_quiet_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    preset = str(query.data or "").split(":", 1)[1]
    presets = {"23_07": ("23:00", "07:00", True), "22_08": ("22:00", "08:00", True), "off": ("23:00", "07:00", False)}
    values = presets.get(preset)
    if not values:
        await query.answer("بازه سکوت نامعتبر است", show_alert=True)
        return
    with_db(lambda db: set_notification_quiet_hours(db, query.from_user.id, values[0], values[1], enabled=values[2]))
    await query.answer("ساعات سکوت ذخیره شد")
    await _render_account_notifications(query)


# ───────────────────────────── User account center ───────────────────────────
_ACCOUNT_ORDER_STATUS = {
    "pending": "⏳ در انتظار بررسی",
    "approving": "🔄 در حال تأیید",
    "approved": "✅ تأییدشده",
    "rejected": "❌ ردشده",
}


def _account_rows() -> list[list[InlineKeyboardButton]]:
    return [
        [
            InlineKeyboardButton("💎 اشتراک و خریدها", callback_data="account_vip"),
            InlineKeyboardButton("🎓 آموزش‌های من", callback_data="account_education"),
        ],
        [
            InlineKeyboardButton("🏆 امتیاز و جوایز", callback_data="account_rewards"),
            InlineKeyboardButton("📋 فعالیت و پشتیبانی", callback_data="account_activity"),
        ],
        [
            InlineKeyboardButton("🔔 تنظیم اعلان‌ها", callback_data="account_notifications"),
            InlineKeyboardButton("🔐 حریم خصوصی", callback_data="account_privacy"),
        ],
        [
            InlineKeyboardButton("🔄 تازه‌سازی", callback_data="u_account"),
            InlineKeyboardButton("🏠 منوی اصلی", callback_data="home"),
        ],
    ]


def _account_back() -> list[list[InlineKeyboardButton]]:
    return [[InlineKeyboardButton("🔙 حساب من", callback_data="u_account")]]


def _account_display_name(snapshot: dict[str, Any]) -> str:
    user = snapshot.get("user", {})
    full_name = " ".join(
        value.strip()
        for value in (str(user.get("first_name") or ""), str(user.get("last_name") or ""))
        if value.strip()
    )
    return full_name or str(user.get("username") or snapshot.get("user_id") or "کاربر")


async def u_account(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    register_current_user(update)
    db = load_db()
    snapshot = user_account_snapshot(db, query.from_user.id)
    points = int(snapshot["points"])
    rank = snapshot.get("rank")
    vip_text = (
        f"فعال تا {display_dt(snapshot.get('vip_expires_at'))} — {int(snapshot.get('vip_days_left', 0))} روز باقی‌مانده"
        if snapshot.get("vip_active")
        else "غیرفعال"
    )
    await edit(
        query,
        "👤 <b>حساب من</b>\n\n"
        f"سلام <b>{esc(_account_display_name(snapshot))}</b> 👋\n"
        f"🆔 شناسه: <code>{esc(snapshot['user_id'])}</code>\n"
        f"📅 عضویت از: <b>{display_dt(snapshot.get('created_at'))}</b>\n"
        f"🕒 آخرین فعالیت: <b>{display_dt(snapshot.get('last_seen_at'))}</b>\n\n"
        f"🏷 دسته کاربر: <b>{esc(snapshot.get('primary_category_label') or 'کاربر عادی')}</b>\n"
        f"💎 وضعیت VIP: <b>{esc(vip_text)}</b>\n"
        f"⭐ مانده امتیاز: <b>{points:,}</b> | رتبه: <b>{rank or '—'}</b>\n"
        f"➕ امتیاز دریافتی: <b>{int(snapshot.get('points_received', 0)):,}</b>"
        f" | ➖ خرج‌شده: <b>{int(snapshot.get('points_spent', 0)):,}</b>\n"
        f"🎖 سطح: <b>{esc(get_level(points, db))}</b> | لیگ: <b>{esc(get_league(points))}</b>\n\n"
        f"🧾 خرید VIP: <b>{snapshot['vip_approved_count']}</b> تأییدشده"
        f" | تمدید: <b>{snapshot.get('vip_renewal_count', 0)}</b>"
        f" | <b>{snapshot['vip_pending_count']}</b> در انتظار\n"
        f"🎓 آموزش خریداری‌شده: <b>{snapshot['accessible_lesson_count']}</b>\n"
        f"🎫 تیکت باز: <b>{snapshot['open_ticket_count']}</b>\n"
        f"🔔 هشدار قیمت فعال: <b>{snapshot['active_alert_count']}</b>",
        _account_rows(),
    )


async def account_privacy(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    answer_callback: bool = True,
) -> None:
    query = update.callback_query
    if query:
        if answer_callback:
            await query.answer()
        user_id = query.from_user.id
    else:
        user_id = update.effective_user.id
    row = load_db().get("privacy_requests", {}).get(str(user_id), {})
    status = str(row.get("status") or "none") if isinstance(row, dict) else "none"
    status_text = {
        "pending": f"در انتظار حذف تا <code>{esc(row.get('execute_after'))}</code>",
        "cancelled": "لغوشده",
        "completed": "انجام‌شده",
        "none": "درخواستی ثبت نشده",
    }.get(status, status)
    rows = [
        [InlineKeyboardButton("📦 دریافت نسخه اطلاعات من", callback_data="privacy_export")],
    ]
    if status == "pending":
        rows.append([InlineKeyboardButton("↩️ لغو درخواست حذف", callback_data="privacy_delete_cancel")])
    else:
        rows.append([InlineKeyboardButton("🗑 درخواست حذف حساب", callback_data="privacy_delete_request")])
    rows += _account_back()
    text = (
        "🔐 <b>حریم خصوصی و اطلاعات من</b>\n\n"
        "می‌توانید نسخه JSON اطلاعات ذخیره‌شده را دریافت کنید یا حذف حساب را درخواست دهید. "
        "رکوردهای مالی ضروری پس از حذف فقط به‌صورت ناشناس نگهداری می‌شوند.\n\n"
        f"وضعیت درخواست حذف: <b>{status_text}</b>\n"
        f"دوره نگهداری رخدادها: <b>{SETTINGS.privacy_retention_days} روز</b>"
    )
    if query:
        await edit(query, text, rows)
    else:
        await reply(update, text, rows)


async def privacy_export(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query:
        await query.answer("در حال ساخت فایل…")
        user_id = query.from_user.id
        message = query.message
    else:
        user_id = update.effective_user.id
        message = update.effective_message
    payload = export_user_json(load_db(), user_id)
    file_obj = io.BytesIO(payload)
    file_obj.name = f"vordex-user-{user_id}.json"
    await message.reply_document(
        document=file_obj,
        caption="📦 نسخه اطلاعات ذخیره‌شده شما در VordexFX",
    )


async def privacy_delete_request(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    rows = [
        [InlineKeyboardButton("✅ تأیید درخواست حذف", callback_data="privacy_delete_confirm")],
        [InlineKeyboardButton("❌ انصراف", callback_data="account_privacy")],
    ]
    await edit(
        query,
        "⚠️ <b>تأیید حذف حساب</b>\n\n"
        f"درخواست پس از <b>{SETTINGS.privacy_delete_grace_days} روز</b> اجرا می‌شود و تا آن زمان قابل لغو است. "
        "پروفایل، امتیازها، هشدارها و محتوای شخصی حذف می‌شوند؛ رکوردهای مالی فقط ناشناس خواهند شد.",
        rows,
    )


async def privacy_delete_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    row = with_db(
        lambda db: request_account_deletion(
            db, query.from_user.id, SETTINGS.privacy_delete_grace_days
        )
    )
    await query.answer("درخواست ثبت شد", show_alert=True)
    await edit(
        query,
        "✅ درخواست حذف حساب ثبت شد.\n"
        f"زمان اجرا: <code>{esc(row['execute_after'])}</code>\n"
        "تا قبل از آن می‌توانید درخواست را لغو کنید.",
        [[InlineKeyboardButton("↩️ لغو درخواست حذف", callback_data="privacy_delete_cancel")], *_account_back()],
    )


async def privacy_delete_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    changed = with_db(lambda db: cancel_account_deletion(db, query.from_user.id))
    await query.answer("درخواست لغو شد" if changed else "درخواست فعالی وجود ندارد", show_alert=not changed)
    await account_privacy(update, context, answer_callback=False)


async def privacy_cleanup_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    def cleanup(db: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, int]]:
        completed = process_due_deletions(db)
        counts = retention_cleanup(db, SETTINGS.privacy_retention_days)
        return completed, counts
    completed, counts = with_db(cleanup)
    if completed:
        logger.info("Completed %s privacy deletion requests", len(completed))
    if any(counts.values()):
        logger.info("Privacy retention cleanup: %s", counts)


async def privacy_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await account_privacy(update, context)


async def export_me_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await privacy_export(update, context)


async def delete_me_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await reply(
        update,
        "برای ثبت امن درخواست حذف، وارد بخش حریم خصوصی شوید.",
        [[InlineKeyboardButton("🔐 حریم خصوصی", callback_data="account_privacy")]],
    )


async def account_vip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    snapshot = user_account_snapshot(load_db(), query.from_user.id)
    vip_text = (
        f"✅ فعال تا {display_dt(snapshot.get('vip_expires_at'))}"
        if snapshot.get("vip_active")
        else "❌ غیرفعال"
    )
    lines = [
        "💎 <b>اشتراک و خریدهای من</b>",
        "",
        f"وضعیت اشتراک: <b>{vip_text}</b>",
        f"روز باقی‌مانده: <b>{int(snapshot.get('vip_days_left', 0))}</b>",
        f"تعداد سفارش‌ها: <b>{snapshot['vip_order_count']}</b>",
        f"خریدهای تأییدشده: <b>{snapshot['vip_approved_count']}</b>",
        f"تعداد تمدیدها: <b>{snapshot.get('vip_renewal_count', 0)}</b>",
        f"مجموع پرداخت تأییدشده: <b>{int(snapshot['vip_spend']):,} تومان</b>",
        "",
        "<b>آخرین سفارش‌ها</b>",
    ]
    orders = snapshot["vip_orders"][:8]
    if not orders:
        lines.append("هنوز سفارش VIP ثبت نشده است.")
    for row in orders:
        status = _ACCOUNT_ORDER_STATUS.get(str(row.get("status")), str(row.get("status") or "نامشخص"))
        lines.append(
            f"• <code>{esc(row.get('order_id'))}</code> | {int(row.get('price', 0) or 0):,} تومان"
            f" | {esc(status)} | {display_dt(row.get('created_at'))}"
        )
    rows = [
        [InlineKeyboardButton("💎 خرید/تمدید VIP", callback_data="u_vip")],
        *_account_back(),
    ]
    await edit(query, "\n".join(lines), rows)


async def account_education(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    snapshot = user_account_snapshot(load_db(), query.from_user.id)
    lines = [
        "🎓 <b>آموزش‌های من</b>",
        "",
        f"دسترسی فعال: <b>{snapshot['accessible_lesson_count']}</b> آموزش",
        f"سفارش تأییدشده: <b>{snapshot['education_approved_count']}</b>",
        f"سفارش در انتظار: <b>{snapshot['education_pending_count']}</b>",
        f"مجموع پرداخت: <b>{int(snapshot['education_spend']):,} تومان</b>",
        "",
        "<b>آموزش‌های در دسترس</b>",
    ]
    lessons = snapshot["accessible_lessons"][:12]
    if not lessons:
        lines.append("هنوز آموزش پولی برای حساب شما فعال نشده است.")
    for lesson in lessons:
        lines.append(f"• {esc(lesson.get('title') or 'بدون عنوان')}")
    lines.extend(["", "<b>آخرین سفارش‌ها</b>"])
    orders = snapshot["education_orders"][:6]
    if not orders:
        lines.append("سفارشی ثبت نشده است.")
    for row in orders:
        status = _ACCOUNT_ORDER_STATUS.get(str(row.get("status")), str(row.get("status") or "نامشخص"))
        lines.append(
            f"• <code>{esc(row.get('order_id'))}</code> | {esc(row.get('lesson_title') or 'آموزش')}"
            f" | {esc(status)}"
        )
    rows = [[InlineKeyboardButton("📚 ورود به آموزش", callback_data="u_edu")], *_account_back()]
    await edit(query, "\n".join(lines), rows)


async def account_rewards(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    db = load_db()
    snapshot = user_account_snapshot(db, query.from_user.id)
    points = int(snapshot["points"])
    lines = [
        "🏆 <b>امتیاز، معرفی و جوایز</b>",
        "",
        f"⭐ امتیاز فعلی: <b>{points:,}</b>",
        f"➕ کل امتیاز دریافتی: <b>{int(snapshot.get('points_received', 0)):,}</b>",
        f"➖ کل امتیاز خرج‌شده: <b>{int(snapshot.get('points_spent', 0)):,}</b>",
        f"🔄 تعداد گردش‌های امتیاز: <b>{int(snapshot.get('point_transaction_count', 0))}</b>",
        f"🎖 سطح: <b>{esc(get_level(points, db))}</b>",
        f"🏅 لیگ: <b>{esc(get_league(points))}</b>",
        f"📊 رتبه کل: <b>{snapshot.get('rank') or '—'}</b>",
        f"👥 دعوت موفق: <b>{snapshot['referral_count']}</b>",
        f"🎁 امتیاز معرفی: <b>{snapshot['referral_points']}</b>",
        f"📦 جوایز ثبت‌شده: <b>{snapshot['reward_count']}</b>",
        f"⏳ درخواست جایزه در انتظار: <b>{snapshot['pending_reward_count']}</b>",
        "",
        "<b>آخرین جوایز</b>",
    ]
    rewards = list(reversed(snapshot["rewards"]))[:6]
    if not rewards:
        lines.append("هنوز جایزه‌ای در حساب شما ثبت نشده است.")
    for row in rewards:
        lines.append(
            f"• {esc(row.get('title') or row.get('reward_name') or 'جایزه')}"
            f" | {esc(row.get('status') or 'نامشخص')}"
        )
    rows = [
        [InlineKeyboardButton("🎁 فروشگاه جوایز", callback_data="u_rewards"), InlineKeyboardButton("👥 لینک معرف", callback_data="u_referral")],
        [InlineKeyboardButton("🏅 لیدربورد", callback_data="u_leaderboard"), InlineKeyboardButton("✅ مأموریت‌ها", callback_data="u_missions")],
        *_account_back(),
    ]
    await edit(query, "\n".join(lines), rows)


async def account_activity(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    snapshot = user_account_snapshot(load_db(), query.from_user.id)
    lines = [
        "📋 <b>فعالیت و پشتیبانی</b>",
        "",
        f"🎫 کل تیکت‌ها: <b>{snapshot['ticket_count']}</b>",
        f"🟢 تیکت باز: <b>{snapshot['open_ticket_count']}</b>",
        f"🔔 هشدار قیمت فعال: <b>{snapshot['active_alert_count']}</b>",
        f"✅ مأموریت انجام‌شده: <b>{snapshot['completed_mission_count']}/{snapshot['mission_count']}</b>",
        f"📊 کل فعالیت ثبت‌شده: <b>{int(snapshot.get('activity_total', 0)):,}</b>",
        f"🕒 آخرین رویداد: <b>{display_dt(snapshot.get('last_activity_at'))}</b>",
        "",
        "<b>آخرین تیکت‌ها</b>",
    ]
    tickets = snapshot["tickets"][:6]
    if not tickets:
        lines.append("هنوز تیکتی ثبت نکرده‌اید.")
    for row in tickets:
        icon = "🟢" if row.get("status") == "open" else "⚪️"
        lines.append(
            f"• {icon} #{int(row.get('id', 0) or 0)} — {esc(row.get('subject') or 'پشتیبانی')}"
            f" | {display_dt(row.get('updated_at') or row.get('created_at'))}"
        )
    rows = [
        [InlineKeyboardButton("🎫 مرکز پشتیبانی", callback_data="u_support"), InlineKeyboardButton("🔔 هشدارهای قیمت", callback_data="price_alerts")],
        *_account_back(),
    ]
    await edit(query, "\n".join(lines), rows)


# ─────────────────────── Score, referrals, rewards, missions ─────────────────
async def u_score(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    db = load_db()
    points = int(db.get("user_points", {}).get(str(query.from_user.id), 0))
    vip = db.get("vip_users", {}).get(str(query.from_user.id), {})
    vip_text = f"فعال تا {display_dt(vip.get('expires_at'))}" if is_vip(db, query.from_user.id) else "غیرفعال"
    await edit(
        query,
        "🏆 <b>وضعیت حساب شما</b>\n\n"
        f"⭐ امتیاز: <b>{points}</b>\n"
        f"🎖 سطح: <b>{esc(get_level(points, db))}</b>\n"
        f"🏅 لیگ: <b>{esc(get_league(points))}</b>\n"
        f"💎 VIP: <b>{esc(vip_text)}</b>",
        back("home"),
    )


async def u_leaderboard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    db = load_db()
    top = sorted(db.get("user_points", {}).items(), key=lambda item: (-int(item[1]), item[0]))[:10]
    lines = ["🏆 <b>لیدربورد TOP 10</b>", ""]
    medals = ["🥇", "🥈", "🥉"]
    for index, (uid, points) in enumerate(top):
        user = db.get("users", {}).get(str(uid), {})
        name = user.get("username") or user.get("first_name") or uid
        prefix = medals[index] if index < 3 else f"{index + 1}."
        lines.append(f"{prefix} {esc(name)} — <b>{int(points)}</b>")
    if not top:
        lines.append("هنوز امتیازی ثبت نشده است.")
    await edit(query, "\n".join(lines), back("home"))


async def u_referral(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    data = with_db(lambda db: ensure_referral(db, query.from_user.id))
    username = _remember_runtime_bot_username(getattr(context.bot, "username", None))
    if not username:
        await query.answer("نام کاربری ربات هنوز از تلگرام دریافت نشده است؛ چند ثانیه بعد دوباره تلاش کنید.", show_alert=True)
        return
    link = f"https://t.me/{username}?start={data['code']}"
    await edit(
        query,
        "👥 <b>لینک معرفی شما</b>\n\n"
        f"🔗 <code>{esc(link)}</code>\n\n"
        f"👤 دعوت‌های ثبت‌شده: <b>{len(data.get('invited', []))}</b>\n"
        f"⭐ امتیاز دریافت‌شده: <b>{int(data.get('points_awarded', 0))}</b>\n\n"
        f"هر {SETTINGS.referral_batch_size} دعوت معتبر، {SETTINGS.referral_batch_points} امتیاز دارد.",
        back("home"),
    )


async def u_rewards(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    with_db(ensure_discount_system)
    db = load_db()
    points = int(db.get("user_points", {}).get(str(query.from_user.id), 0))
    rows: list[list[InlineKeyboardButton]] = []
    for item in db.get("settings", {}).get("rewardItems", []):
        icon = "✅" if points >= int(item.get("points", 0)) else "🔒"
        rows.append(
            [
                InlineKeyboardButton(
                    f"{icon} {item.get('name')} ({int(item.get('points', 0))} امتیاز)", callback_data=f"redeem:{item.get('id')}"
                )
            ]
        )
    rows += back("home")
    await edit(query, f"🎁 <b>فروشگاه جوایز</b>\n⭐ امتیاز شما: <b>{points}</b>", with_webapp(rows))


async def redeem_reward(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    try:
        reward_id = int(query.data.split(":", 1)[1])
    except ValueError:
        await query.answer("جایزه نامعتبر است.", show_alert=True)
        return

    def redeem(db: dict) -> tuple[str, dict | None, str | None]:
        ensure_discount_system(db)
        uid = str(query.from_user.id)
        item = next((item for item in db.get("settings", {}).get("rewardItems", []) if int(item.get("id", -1)) == reward_id), None)
        if not item:
            return "error", None, "جایزه پیدا نشد."
        points = int(db.get("user_points", {}).get(uid, 0))
        cost = int(item.get("points", 0))
        if points < cost:
            return "error", None, f"امتیاز کافی ندارید ({points}/{cost})."
        add_points(db, uid, -cost, f"reward:{reward_id}")
        discount = int(item.get("discountPct", 0) or 0)
        if discount > 0:
            try:
                code, auto_created = assign_discount_from_pool(
                    db,
                    discount,
                    uid,
                    issued_via=f"reward:{reward_id}",
                    allow_auto_create=True,
                )
            except ValueError as exc:
                add_points(db, uid, cost, f"reward_refund:{reward_id}")
                return "error", None, str(exc)
            remaining = discount_stock_snapshot(db).get(discount, 0)
            reward = record_user_reward(
                db,
                uid,
                item["name"],
                reward_type="discount",
                detail=f"{code['percent']}% | {code['code']}",
                source="reward_shop",
                status="delivered",
                reference_id=code["code"],
            )
            return "discount", {"item": item, "code": code, "remaining": remaining, "auto_created": auto_created, "reward": reward}, None
        request = create_reward_request(db, uid, item)
        reward = record_user_reward(
            db,
            uid,
            item["name"],
            reward_type="manual",
            detail="در انتظار تحویل ادمین",
            source="reward_shop",
            status="pending",
            reference_id=request["id"],
        )
        return "request", {"item": item, "request": request, "reward": reward}, None

    kind, payload, error = with_db(redeem)
    if kind == "error" or not payload:
        await query.answer(error or "دریافت جایزه انجام نشد.", show_alert=True)
        return
    if kind == "discount":
        code = payload["code"]
        await edit(
            query,
            f"✅ جایزه به‌صورت خودکار تحویل شد.\n\n🎟 کد اختصاصی <b>{code['percent']}٪</b> شما:\n<code>{code['code']}</code>\nمهلت: {display_dt(code['expires_at'])}",
            back("u_rewards"),
        )
        if int(payload.get("remaining", 0)) <= 1:
            for admin_id in _admin_ids_for_permission(PERMISSION_DISCOUNTS):
                try:
                    await _telegram_request_with_button_fallback(context.bot.send_message, 
                        admin_id,
                        f"⚠️ موجودی کد تخفیف {code['percent']}٪ به {int(payload.get('remaining', 0))} رسیده است. از پنل تخفیف موجودی را شارژ کنید.",
                    )
                except TelegramError:
                    logger.exception("Could not send discount low-stock warning")
        return

    request_data = payload["request"]
    for admin_id in _admin_ids_for_permission(PERMISSION_REWARD_REQUESTS):
        try:
            await _telegram_request_with_button_fallback(context.bot.send_message, 
                admin_id,
                "🎁 <b>درخواست جایزه جدید</b>\n"
                f"🆔 درخواست: <code>{request_data['id']}</code>\n"
                f"👤 کاربر: <code>{query.from_user.id}</code>\n"
                f"🎁 جایزه: <b>{esc(request_data['reward_name'])}</b>",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("✅ انجام شد", callback_data=f"reward_done:{request_data['id']}")]]
                ),
            )
        except TelegramError:
            logger.exception("Could not notify admin about reward request")
    await edit(query, "✅ درخواست جایزه ثبت شد. ادمین پس از بررسی با شما تماس می‌گیرد.", back("u_rewards"))



async def u_my_rewards(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    rows = rewards_for_user(load_db(), query.from_user.id, limit=15)
    lines = ["🎁 <b>جایزه‌های من</b>", ""]
    status_text = {"pending": "⏳ در انتظار", "delivered": "✅ تحویل‌شده", "cancelled": "❌ لغوشده"}
    for item in rows:
        lines.append(
            f"• #{item['id']} | <b>{esc(item.get('title'))}</b>\n"
            f"  {status_text.get(item.get('status'), esc(item.get('status')))} | {display_dt(item.get('created_at'))}"
            + (f"\n  <code>{esc(str(item.get('detail') or '')[:120])}</code>" if item.get('detail') else "")
        )
    if not rows:
        lines.append("هنوز جایزه‌ای برای شما ثبت نشده است.")
    await edit(query, "\n".join(lines), back("home"))


async def a_user_rewards(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_USER_REWARDS):
        return
    query = update.callback_query
    await query.answer()
    uid = None
    if ":" in str(query.data):
        uid = query.data.split(":", 1)[1]
    rows = load_db().get("user_rewards", [])
    if uid:
        rows = [row for row in rows if str(row.get("user_id")) == str(uid)]
    rows = list(reversed(rows))[:15]
    lines = ["🎁 <b>جوایز کاربران</b>", ""]
    for item in rows:
        lines.append(
            f"• #{item.get('id')} | کاربر <code>{esc(item.get('user_id'))}</code> | {esc(item.get('title'))} | {esc(item.get('status'))}"
            + (f" | <code>{esc(str(item.get('detail') or '')[:120])}</code>" if item.get('detail') else "")
        )
    if not rows:
        lines.append("جایزه‌ای ثبت نشده است.")
    await edit(query, "\n".join(lines), back("admin_home"))


async def a_reward_points(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_REWARD_POINTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    items = load_db().get("settings", {}).get("rewardItems", [])
    rows = [[InlineKeyboardButton(f"{item.get('name')} — {int(item.get('points',0))} امتیاز", callback_data=f"reward_points:{item.get('id')}")] for item in items]
    rows.append(back("admin_home")[0])
    await edit(query, "⚙️ جایزه‌ای را برای تغییر امتیاز انتخاب کنید:", rows)
    return ConversationHandler.END


async def reward_points_select(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_REWARD_POINTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    context.user_data["reward_points_id"] = int(query.data.split(":", 1)[1])
    await edit(query, "امتیاز جدید جایزه را وارد کنید:", back("a_reward_points"))
    return REWARD_POINTS_INPUT


async def reward_points_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_REWARD_POINTS):
        return ConversationHandler.END
    try:
        points = int((update.effective_message.text or "").replace(",", "").strip())
        reward_id = int(context.user_data.get("reward_points_id"))
        item = with_db(lambda db: set_reward_points(db, reward_id, points))
        with_db(lambda db: audit(db, update.effective_user.id, "reward_points_change", f"{reward_id}:{points}"))
    except (ValueError, TypeError) as exc:
        await reply(update, f"❌ {esc(exc)}")
        return REWARD_POINTS_INPUT
    context.user_data.pop("reward_points_id", None)
    await reply(update, f"✅ امتیاز «{esc(item.get('name'))}» به <b>{points}</b> تغییر کرد.", back("a_reward_points"))
    return ConversationHandler.END


async def u_missions(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    db = load_db()
    period_labels = {"one_time": "یک‌بار", "daily": "روزانه", "weekly": "هفتگی", "monthly": "ماهانه"}
    lines = ["✅ <b>مأموریت‌های شما</b>", ""]
    visible = [item for item in db.get("missions", []) if isinstance(item, dict) and mission_available(item)]
    for mission in visible:
        snapshot = mission_progress_snapshot(db, query.from_user.id, mission)
        icon = "✅" if snapshot["completed"] else "⏳"
        lines.append(
            f"{icon} <b>{esc(mission.get('title'))}</b>\n"
            f"   پیشرفت: {snapshot['progress']}/{snapshot['target']} | "
            f"{period_labels.get(str(mission.get('period')), mission.get('period'))} | "
            f"پاداش: {int(mission.get('reward', 0) or 0)} امتیاز"
        )
        if mission.get("description"):
            lines.append(f"   {esc(str(mission.get('description'))[:300])}")
    if not visible:
        lines.append("مأموریت فعالی تعریف نشده است.")
    await edit(query, "\n".join(lines)[:3900], back("home"))

# ───────────────────── Built-in bot guide and internal search ─────────────────
def _bot_guide_rows() -> list[list[InlineKeyboardButton]]:
    keys = list(BOT_GUIDE_TOPICS)
    buttons = [
        InlineKeyboardButton(f"📘 {BOT_GUIDE_TOPICS[key]['title']}", callback_data=f"bot_guide:{key}")
        for key in keys
    ]
    rows = [buttons[index:index + 2] for index in range(0, len(buttons), 2)]
    rows.extend(standard_user_nav(section_callback="nav_user:growth", section_label="🧭 خدمات و پشتیبانی"))
    return rows


async def u_bot_guide(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    await edit(
        query,
        "📘 <b>آموزش کامل کار با ربات</b>\n\n"
        "این راهنما برای تمام کاربران فعال است. موضوع موردنظر را انتخاب کنید؛ در پایان هر بخش، دکمه ورود مستقیم به همان ابزار وجود دارد.",
        _bot_guide_rows(),
    )


async def bot_guide_topic(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    key = str(query.data or "").split(":", 1)[1]
    topic = BOT_GUIDE_TOPICS.get(key)
    if not topic:
        await query.answer("موضوع راهنما پیدا نشد", show_alert=True)
        return
    destination = str(topic.get("destination") or "home")
    rows = [[InlineKeyboardButton("▶️ ورود به این بخش", callback_data=destination)]]
    rows.extend(
        standard_user_nav(
            previous_callback="u_bot_guide",
            previous_label="↩️ فهرست آموزش ربات",
            section_callback="nav_user:growth",
            section_label="🧭 خدمات و پشتیبانی",
        )
    )
    await edit(
        query,
        f"📘 <b>{esc(topic['title'])}</b>\n\n{esc(topic['body'])}\n\n"
        f"خلاصه: <i>{esc(topic['summary'])}</i>",
        rows,
    )


async def internal_search_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    await edit(
        query,
        "🔎 <b>جست‌وجوی داخلی ربات</b>\n\n"
        "نام بخش، موضوع آموزش، سوال، نماد یا عبارت موردنظر را بفرستید.\n"
        "مثال: <code>خرید اشتراک</code>، <code>حد ضرر</code>، <code>XAUUSD</code> یا <code>ژورنال</code>",
        standard_user_nav(section_callback="nav_user:growth", section_label="🧭 خدمات و پشتیبانی"),
    )
    return INTERNAL_SEARCH_INPUT


async def internal_search_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    term = str(update.effective_message.text or "").strip()
    if len(term) < 2:
        await reply(update, "❌ عبارت جست‌وجو باید حداقل دو کاراکتر باشد.")
        return INTERNAL_SEARCH_INPUT
    results = search_internal(load_db(), update.effective_user.id, term, limit=12)
    if not results:
        await reply(
            update,
            f"🔎 برای <b>{esc(term)}</b> نتیجه‌ای پیدا نشد. عبارت ساده‌تر یا نام نماد را امتحان کنید.",
            [
                [InlineKeyboardButton("🔁 جست‌وجوی دوباره", callback_data="u_search")],
                *standard_user_nav(section_callback="nav_user:growth", section_label="🧭 خدمات و پشتیبانی"),
            ],
        )
        return ConversationHandler.END
    icons = {"guide": "📘", "menu": "🧭", "faq": "❓", "lesson": "📚", "signal": "📡"}
    rows: list[list[InlineKeyboardButton]] = []
    lines = [f"🔎 <b>نتایج جست‌وجو برای {esc(term)}</b>", ""]
    for index, item in enumerate(results, start=1):
        icon = icons.get(str(item.get("kind")), "•")
        lines.append(f"{index}. {icon} <b>{esc(item.get('title'))}</b> — {esc(item.get('subtitle'))}")
        rows.append([InlineKeyboardButton(f"{icon} {str(item.get('title'))[:48]}", callback_data=str(item.get("callback")))])
    rows.append([InlineKeyboardButton("🔁 جست‌وجوی جدید", callback_data="u_search")])
    rows.extend(standard_user_nav(section_callback="nav_user:growth", section_label="🧭 خدمات و پشتیبانی"))
    await reply(update, "\n".join(lines)[:3900], rows)
    return ConversationHandler.END


# ───────────────────────────── Education / FAQ ───────────────────────────────
def _categories(db: dict) -> list[str]:
    return sorted({str(item.get("category", "")).strip() for item in visible_lessons(db) if str(item.get("category", "")).strip()})


async def u_edu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    db = load_db()
    lessons = visible_lessons(db)
    free_count = sum(1 for item in lessons if str(item.get("access_type") or "free") == "free")
    paid_count = sum(1 for item in lessons if str(item.get("access_type") or "free") == "paid")
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton("📘 آموزش کامل کار با ربات", callback_data="u_bot_guide")],
        [InlineKeyboardButton("🔎 جست‌وجو در آموزش و ربات", callback_data="u_search")],
    ]
    if free_count:
        rows.append([InlineKeyboardButton(f"🆓 آموزش رایگان ({free_count})", callback_data="edu_type:free")])
    if paid_count:
        rows.append([InlineKeyboardButton(f"💳 آموزش پولی ({paid_count})", callback_data="edu_type:paid")])
    rows.extend(standard_user_nav(previous_callback="home", previous_label="↩️ منوی اصلی", include_home=False))
    content_status = (
        f"آموزش رایگان: <b>{free_count}</b> | آموزش پولی: <b>{paid_count}</b>"
        if lessons
        else "هنوز درس تخصصی منتشر نشده است؛ آموزش کامل کار با ربات همیشه در دسترس شماست."
    )
    await edit(
        query,
        "📚 <b>مرکز آموزش VordexFX</b>\n\n"
        "از آموزش کار با ربات شروع کنید یا موضوع موردنظر را جست‌وجو کنید. "
        "آموزش‌های رایگان مستقیم باز می‌شوند و آموزش پولی پس از تأیید پرداخت فعال می‌شود.\n\n"
        + content_status,
        with_webapp(rows),
    )


async def edu_type(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    access_type = query.data.split(":", 1)[1]
    db = load_db()
    categories = sorted(
        {
            str(item.get("category", "")).strip()
            for item in visible_lessons(db, access_type=access_type)
            if str(item.get("category", "")).strip()
        }
    )
    if not categories:
        await edit(query, "در این بخش آموزشی ثبت نشده است.", back("u_edu"))
        return
    rows = [
        [InlineKeyboardButton(f"📂 {category}", callback_data=f"edu_cat:{access_type}:{index}")]
        for index, category in enumerate(categories)
    ]
    rows += back("u_edu")
    title = "رایگان" if access_type == "free" else "پولی"
    await edit(query, f"📚 <b>آموزش‌های {title}</b>\nدسته را انتخاب کنید:", rows)


async def edu_category(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    db = load_db()
    parts = query.data.split(":")
    try:
        if len(parts) == 3:
            access_type, index_text = parts[1], parts[2]
            categories = sorted(
                {
                    str(item.get("category", "")).strip()
                    for item in visible_lessons(db, access_type=access_type)
                    if str(item.get("category", "")).strip()
                }
            )
            category = categories[int(index_text)]
        else:
            access_type = "free"
            categories = _categories(db)
            category = categories[int(parts[1])]
    except (ValueError, IndexError):
        await query.answer("دسته پیدا نشد؛ دوباره وارد آموزش شوید.", show_alert=True)
        return
    lessons = [
        item
        for item in visible_lessons(db, access_type=access_type)
        if item.get("category") == category
    ]
    rows = []
    for lesson in lessons:
        allowed = (
            is_vip(db, query.from_user.id)
            if lesson.get("vip")
            else has_education_access(db, query.from_user.id, lesson)
        )
        price = int(lesson.get("price", 0) or 0)
        suffix = "" if access_type == "free" else f" — {price:,} تومان"
        rows.append(
            [
                InlineKeyboardButton(
                    f"{'📖' if allowed else '🔒'} {lesson.get('title')}{suffix}",
                    callback_data=f"lesson:{lesson.get('id')}",
                )
            ]
        )
    rows.append([InlineKeyboardButton("🔙 دسته‌ها", callback_data=f"edu_type:{access_type}")])
    await edit(query, f"📂 <b>{esc(category)}</b>", rows)


async def edu_lesson(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not rate_limit_allow(query.from_user.id, "lesson_open", 1):
        await query.answer("کمی آهسته‌تر لطفاً.", show_alert=False)
        return
    await query.answer()
    try:
        lesson_id = int(query.data.split(":", 1)[1])
    except ValueError:
        await query.answer("درس نامعتبر است.", show_alert=True)
        return

    def fetch(db: dict[str, Any]):
        lesson = find_education_lesson(db, lesson_id)
        if not lesson or not lesson.get("active", True) or lesson.get("status", "published") != "published":
            return None, False
        allowed = (
            is_vip(db, query.from_user.id)
            if lesson.get("vip")
            else has_education_access(db, query.from_user.id, lesson)
        )
        if allowed:
            lesson["views"] = int(lesson.get("views", 0)) + 1
        return dict(lesson), allowed

    lesson, allowed = with_db(fetch)
    if not lesson:
        await query.answer("درس پیدا نشد.", show_alert=True)
        return
    if not allowed:
        price = int(lesson.get("price", 0) or 0)
        settings = load_db().get("vip_settings", {})
        card = str(settings.get("card_number") or "تنظیم نشده")
        owner = str(settings.get("owner_name") or "تنظیم نشده")
        rows = [
            [InlineKeyboardButton("💳 خرید و ارسال فیش", callback_data=f"edu_buy:{lesson_id}")],
            [InlineKeyboardButton("🔙 آموزش پولی", callback_data="edu_type:paid")],
        ]
        await edit(
            query,
            f"🔒 <b>{esc(lesson.get('title'))}</b>\n\n"
            f"مبلغ: <b>{price:,} تومان</b>\n"
            f"شماره کارت: <code>{esc(card)}</code>\n"
            f"به نام: <b>{esc(owner)}</b>\n\n"
            "پس از واریز، تصویر فیش را ارسال کنید. دسترسی پس از تأیید ادمین دائمی باز می‌شود.",
            rows,
        )
        return
    raw_chunks = chunk_text(str(lesson.get("text", "")), limit=3000)
    title = esc(lesson.get("title"))
    progress = lesson_progress(load_db(), query.from_user.id, lesson_id)
    rating_count = int(lesson.get("rating_count", 0) or 0)
    rating_avg = (float(lesson.get("rating_total", 0) or 0) / rating_count) if rating_count else 0.0
    first = (
        f"📖 <b>{title}</b>\n"
        f"📚 {esc(lesson.get('course') or lesson.get('category'))} / {esc(lesson.get('chapter') or 'فصل ۱')}\n"
        f"⏱ {int(lesson.get('duration_minutes', 5) or 5)} دقیقه\n\n"
        f"{esc(raw_chunks[0] if raw_chunks else '')}\n\n"
        f"👁 {int(lesson.get('views', 0))} | ⭐ {rating_avg:.1f} ({rating_count}) | "
        f"{'✅ مطالعه‌شده' if progress.get('completed') else '⏳ در حال مطالعه'}"
    )
    rows = [
        [InlineKeyboardButton("✅ علامت‌گذاری به‌عنوان مطالعه‌شده", callback_data=f"lesson_complete:{lesson_id}")],
        [
            InlineKeyboardButton("⭐ ۱", callback_data=f"lesson_rate:{lesson_id}:1"),
            InlineKeyboardButton("⭐ ۳", callback_data=f"lesson_rate:{lesson_id}:3"),
            InlineKeyboardButton("⭐ ۵", callback_data=f"lesson_rate:{lesson_id}:5"),
        ],
        [InlineKeyboardButton("🔙 آموزش", callback_data="u_edu")],
    ]
    await edit(query, first, rows)
    for extra in raw_chunks[1:]:
        await query.message.reply_text(esc(extra), parse_mode=ParseMode.HTML)


async def lesson_complete_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    lesson_id = query.data.split(":", 1)[1]
    try:
        with_db(lambda db: mark_lesson_complete(db, query.from_user.id, lesson_id))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    with_db(lambda db: record_event(db, query.from_user.id, "complete_lesson"))
    await query.answer("پیشرفت شما ثبت شد", show_alert=True)


async def lesson_rate_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    _, lesson_id, rating = query.data.split(":", 2)
    try:
        with_db(lambda db: rate_lesson(db, query.from_user.id, lesson_id, int(rating)))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await query.answer("امتیاز شما ثبت شد", show_alert=True)


async def education_buy_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    lesson_id = int(query.data.split(":", 1)[1])
    db = load_db()
    lesson = next(
        (item for item in db.get("lessons", []) if int(item.get("id", 0) or 0) == lesson_id),
        None,
    )
    if not lesson or str(lesson.get("access_type") or "free") != "paid":
        await query.answer("این آموزش قابل خرید نیست", show_alert=True)
        return ConversationHandler.END
    if has_education_access(db, query.from_user.id, lesson):
        await query.answer("دسترسی این آموزش قبلاً برای شما فعال شده است", show_alert=True)
        return ConversationHandler.END
    vip_settings = db.get("vip_settings", {})
    if int(lesson.get("price", 0) or 0) <= 0 or not str(vip_settings.get("card_number") or "").strip() or not str(
        vip_settings.get("owner_name") or ""
    ).strip():
        await query.answer("اطلاعات پرداخت این آموزش هنوز توسط ادمین کامل نشده است", show_alert=True)
        return ConversationHandler.END
    context.user_data["education_lesson_id"] = lesson_id
    await edit(query, "📸 تصویر واضح فیش پرداخت آموزش را ارسال کنید:", back("u_edu"))
    return EDUCATION_RECEIPT


async def education_receipt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    lesson_id = context.user_data.pop("education_lesson_id", None)
    if not lesson_id or not update.message.photo:
        await reply(update, "❌ تصویر فیش دریافت نشد. دوباره تلاش کنید.")
        return EDUCATION_RECEIPT
    try:
        order = with_db(
            lambda db: create_education_order(db, update.effective_user.id, lesson_id, update.message.photo[-1].file_id)
        )
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}", back("u_edu"))
        return ConversationHandler.END
    caption = (
        "🎓 <b>پرداخت آموزش جدید</b>\n"
        f"سفارش: <code>{order['order_id']}</code>\n"
        f"کاربر: <code>{order['user_id']}</code>\n"
        f"آموزش: <b>{esc(order['lesson_title'])}</b>\n"
        f"مبلغ: <b>{int(order['price']):,} تومان</b>"
    )
    keyboard = InlineKeyboardMarkup(
        [[
            InlineKeyboardButton("✅ تأیید", callback_data=f"edu_order_approve:{order['order_id']}"),
            InlineKeyboardButton("❌ رد", callback_data=f"edu_order_reject:{order['order_id']}"),
        ]]
    )
    for admin_id in _admin_ids_for_permission(PERMISSION_PAID_EDUCATION):
        try:
            await _telegram_request_with_button_fallback(context.bot.send_photo, admin_id, order["receipt_file_id"], caption=caption, parse_mode=ParseMode.HTML, reply_markup=keyboard)
        except TelegramError:
            logger.exception("Could not notify admin about education order %s", order["order_id"])
    await reply(update, "✅ فیش ثبت شد. بعد از بررسی ادمین، نتیجه برای شما ارسال می‌شود.", back("u_edu"))
    return ConversationHandler.END


async def education_receipt_invalid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await reply(update, "❌ لطفاً فقط تصویر فیش را ارسال کنید.")
    return EDUCATION_RECEIPT


async def education_order_review(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_PAID_EDUCATION):
        return
    query = update.callback_query
    await query.answer()
    action, order_id = query.data.split(":", 1)
    approve = action.endswith("approve")
    try:
        order = with_db(lambda db: approve_education_order(db, order_id, query.from_user.id, approve))
        with_db(lambda db: audit(db, query.from_user.id, "education_order_review", f"{order_id}:{approve}"))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    try:
        if approve:
            text = f"✅ پرداخت آموزش «{esc(order['lesson_title'])}» تأیید شد و دسترسی شما فعال است."
        else:
            text = f"❌ پرداخت آموزش «{esc(order['lesson_title'])}» تأیید نشد. برای پیگیری تیکت بزنید."
        await _telegram_request_with_button_fallback(context.bot.send_message, int(order["user_id"]), text, parse_mode=ParseMode.HTML)
    except TelegramError:
        logger.warning("Could not notify education buyer %s", order.get("user_id"))
    await mark_callback_message(query, "✅ بررسی شد" if approve else "❌ رد شد")


async def a_edu_orders(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_PAID_EDUCATION):
        return
    query = update.callback_query
    await query.answer()
    orders = [row for row in reversed(load_db().get("education_orders", [])) if isinstance(row, dict)]
    pending = [row for row in orders if row.get("status") == "pending"][:30]
    rows = []
    for row in pending:
        rows.append([
            InlineKeyboardButton(
                f"#{row['order_id']} | {row.get('lesson_title')} | {int(row.get('price', 0)):,}",
                callback_data=f"edu_order_view:{row['order_id']}",
            )
        ])
    rows += back("admin_home")
    await edit(query, f"🎓 <b>پرداخت‌های آموزش</b>\nدر انتظار: <b>{len(pending)}</b>", rows)


async def education_order_view(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_PAID_EDUCATION):
        return
    query = update.callback_query
    await query.answer()
    order_id = query.data.split(":", 1)[1]
    order = find_education_order(load_db(), order_id)
    if not order:
        await query.answer("سفارش پیدا نشد", show_alert=True)
        return
    rows = [[
        InlineKeyboardButton("✅ تأیید", callback_data=f"edu_order_approve:{order_id}"),
        InlineKeyboardButton("❌ رد", callback_data=f"edu_order_reject:{order_id}"),
    ], back("a_edu_orders")[0]]
    caption = (
        f"🎓 <b>{esc(order.get('lesson_title'))}</b>\n"
        f"سفارش: <code>{order_id}</code>\n"
        f"کاربر: <code>{order.get('user_id')}</code>\n"
        f"مبلغ: <b>{int(order.get('price', 0)):,} تومان</b>\n"
        f"وضعیت: <b>{esc(order.get('status'))}</b>"
    )
    try:
        await _telegram_request_with_button_fallback(query.message.reply_photo, order.get("receipt_file_id"), caption=caption, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(rows))
    except TelegramError:
        await edit(query, caption, rows)



def _ticket_attachment_from_message(message: Any) -> dict[str, Any] | None:
    if not message:
        return None
    settings = control_module_state(load_db(), "support")
    if not bool(settings.get("attachments", True)):
        return None
    attachment: dict[str, Any] | None = None
    if getattr(message, "photo", None):
        item = message.photo[-1]
        attachment = {
            "type": "photo",
            "file_id": item.file_id,
            "file_unique_id": item.file_unique_id,
            "file_size": int(getattr(item, "file_size", 0) or 0),
            "caption": str(message.caption or ""),
        }
    elif getattr(message, "document", None):
        item = message.document
        attachment = {
            "type": "document",
            "file_id": item.file_id,
            "file_unique_id": item.file_unique_id,
            "file_name": str(item.file_name or ""),
            "mime_type": str(item.mime_type or ""),
            "file_size": int(item.file_size or 0),
            "caption": str(message.caption or ""),
        }
    elif getattr(message, "video", None):
        item = message.video
        attachment = {
            "type": "video",
            "file_id": item.file_id,
            "file_unique_id": item.file_unique_id,
            "mime_type": str(item.mime_type or "video/mp4"),
            "file_size": int(item.file_size or 0),
            "caption": str(message.caption or ""),
        }
    elif getattr(message, "voice", None):
        item = message.voice
        attachment = {
            "type": "voice",
            "file_id": item.file_id,
            "file_unique_id": item.file_unique_id,
            "mime_type": str(item.mime_type or "audio/ogg"),
            "file_size": int(item.file_size or 0),
            "caption": str(message.caption or ""),
        }
    elif getattr(message, "audio", None):
        item = message.audio
        attachment = {
            "type": "audio",
            "file_id": item.file_id,
            "file_unique_id": item.file_unique_id,
            "file_name": str(item.file_name or ""),
            "mime_type": str(item.mime_type or "audio/mpeg"),
            "file_size": int(item.file_size or 0),
            "caption": str(message.caption or ""),
        }
    if not attachment:
        return None
    max_mb = int(settings.get("max_attachment_mb", 20) or 20)
    if int(attachment.get("file_size", 0) or 0) > max_mb * 1024 * 1024:
        raise ValueError(f"حجم فایل بیشتر از {max_mb} مگابایت است")
    return attachment


def _ticket_body_and_attachment(message: Any) -> tuple[str, dict[str, Any] | None]:
    attachment = _ticket_attachment_from_message(message)
    body = str(getattr(message, "text", None) or getattr(message, "caption", None) or "").strip()
    if not body and attachment:
        labels = {
            "photo": "تصویر پیوست شد",
            "document": "فایل پیوست شد",
            "video": "ویدئو پیوست شد",
            "voice": "پیام صوتی پیوست شد",
            "audio": "فایل صوتی پیوست شد",
        }
        body = labels.get(str(attachment.get("type")), "پیوست ارسال شد")
    if not body:
        raise ValueError("متن یا فایل تیکت را ارسال کنید")
    return body, attachment


def _ticket_attachment_text(attachment: dict[str, Any] | None) -> str:
    if not attachment:
        return ""
    labels = {
        "photo": "🖼 تصویر",
        "document": "📎 فایل",
        "video": "🎬 ویدئو",
        "voice": "🎙 پیام صوتی",
        "audio": "🎵 فایل صوتی",
    }
    label = labels.get(str(attachment.get("type")), "📎 پیوست")
    name = str(attachment.get("file_name") or "").strip()
    return f"{label}{f' — {name}' if name else ''}"


async def _copy_ticket_message(
    context: ContextTypes.DEFAULT_TYPE,
    source_message: Any,
    destination: int,
    *,
    rows: list[list[InlineKeyboardButton]] | None = None,
) -> bool:
    if not source_message or not _ticket_attachment_from_message(source_message):
        return False
    try:
        await _telegram_request_with_button_fallback(
            context.bot.copy_message,
            chat_id=destination,
            from_chat_id=source_message.chat_id,
            message_id=source_message.message_id,
            reply_markup=InlineKeyboardMarkup(rows) if rows else None,
        )
        return True
    except TelegramError:
        logger.warning("Could not copy ticket attachment to %s", destination)
        return False


async def _send_ticket_attachment(
    context: ContextTypes.DEFAULT_TYPE,
    attachment: dict[str, Any] | None,
    destination: int,
    *,
    caption: str = "",
    rows: list[list[InlineKeyboardButton]] | None = None,
) -> bool:
    """Send a stored Telegram attachment by file_id instead of relying on copy_message.

    This works for admin replies even when Telegram cannot copy the original
    private-chat message. Support replies are transactional and are delivered
    independently from the user's optional marketing notification settings.
    """
    transport = ticket_attachment_transport(attachment)
    if not transport:
        return False
    media_type, file_id = transport
    method = {
        "photo": context.bot.send_photo,
        "document": context.bot.send_document,
        "video": context.bot.send_video,
        "voice": context.bot.send_voice,
        "audio": context.bot.send_audio,
    }[media_type]
    media_key = {
        "photo": "photo",
        "document": "document",
        "video": "video",
        "voice": "voice",
        "audio": "audio",
    }[media_type]
    kwargs: dict[str, Any] = {
        "chat_id": int(destination),
        media_key: file_id,
        "reply_markup": InlineKeyboardMarkup(rows) if rows else None,
    }
    clean_caption = str(caption or "").strip()
    if clean_caption:
        kwargs["caption"] = clean_caption[:1000]
        kwargs["parse_mode"] = ParseMode.HTML
    try:
        await _telegram_request_with_button_fallback(method, **kwargs)
        return True
    except TelegramError as exc:
        logger.warning("Could not send ticket %s attachment to %s: %s", media_type, destination, exc)
        return False


async def u_support(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    tickets = user_tickets(load_db(), query.from_user.id)
    open_count = sum(1 for item in tickets if item.get("status") == "open")
    rows = [[InlineKeyboardButton("➕ ثبت تیکت جدید", callback_data="ticket_new")]]
    if tickets:
        rows.append([InlineKeyboardButton(f"📋 تیکت‌های من ({len(tickets)})", callback_data="ticket_user_list")])
    rows += back("home")
    await edit(
        query,
        "🎫 <b>پشتیبانی تیکتی</b>\n\n"
        "پیام شما مستقیماً برای ادمین ارسال می‌شود و پاسخ را داخل همین ربات دریافت می‌کنید.\n"
        f"تیکت باز: <b>{open_count}</b>",
        rows,
    )
    return ConversationHandler.END


async def ticket_new_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    context.user_data.pop("ticket_category", None)
    rows = [
        [
            InlineKeyboardButton("👤 حساب و اشتراک", callback_data="ticket_cat:account"),
            InlineKeyboardButton("💳 پرداخت", callback_data="ticket_cat:payment"),
        ],
        [
            InlineKeyboardButton("🎯 سیگنال", callback_data="ticket_cat:signal"),
            InlineKeyboardButton("🎓 آموزش", callback_data="ticket_cat:education"),
        ],
        [
            InlineKeyboardButton("🛠 مشکل فنی", callback_data="ticket_cat:technical"),
            InlineKeyboardButton("💬 عمومی", callback_data="ticket_cat:general"),
        ],
        back("u_support")[0],
    ]
    await edit(query, "📝 <b>ثبت تیکت جدید</b>\n\nابتدا موضوع تیکت را انتخاب کنید:", rows)
    return TICKET_NEW_MESSAGE


async def ticket_new_category(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    category = query.data.split(":", 1)[1]
    context.user_data["ticket_category"] = category
    await query.answer("موضوع انتخاب شد")
    await edit(
        query,
        "حالا مشکل یا سؤال خود را کامل در یک پیام بنویسید:",
        back("u_support"),
    )
    return TICKET_NEW_MESSAGE


async def ticket_new_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        body, attachment = _ticket_body_and_attachment(update.effective_message)
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}", back("u_support"))
        return TICKET_NEW_MESSAGE
    category = str(context.user_data.pop("ticket_category", "general"))
    priority = "high" if category in {"payment", "technical"} else "normal"
    try:
        ticket = with_db(
            lambda db: create_ticket(
                db,
                update.effective_user.id,
                body,
                subject=(body.splitlines()[0] if body else "پشتیبانی")[:80],
                category=category,
                priority=priority,
                attachment=attachment,
            )
        )
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}", back("u_support"))
        return ConversationHandler.END

    username = f"@{update.effective_user.username}" if update.effective_user.username else "بدون نام کاربری"
    attach_text = _ticket_attachment_text(attachment)
    admin_text = (
        f"🎫 <b>تیکت جدید #{ticket['id']}</b>\n"
        f"کاربر: <code>{update.effective_user.id}</code> — {esc(username)}\n"
        f"دسته: <b>{esc(category)}</b> | اولویت: <b>{esc(priority)}</b>\n"
        f"{esc(attach_text)}\n\n"
        f"{esc(body[:3200])}"
    )
    rows = [[InlineKeyboardButton("مشاهده و پاسخ", callback_data=f"ticket_a:{ticket['id']}")]]
    for admin_id in _admin_ids_for_permission(PERMISSION_TICKETS):
        try:
            media_sent = False
            if attachment:
                media_caption = (
                    f"🎫 <b>تیکت جدید #{ticket['id']}</b>\n"
                    f"کاربر: <code>{update.effective_user.id}</code> — {esc(username)}\n\n"
                    f"{esc(body[:760])}"
                )
                media_sent = await _send_ticket_attachment(
                    context,
                    attachment,
                    admin_id,
                    caption=media_caption,
                    rows=rows,
                )
            if not media_sent:
                await _telegram_request_with_button_fallback(
                    context.bot.send_message,
                    admin_id,
                    admin_text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=InlineKeyboardMarkup(rows),
                )
        except TelegramError:
            logger.warning("Could not notify admin %s about ticket %s", admin_id, ticket["id"])
    await reply(
        update,
        f"✅ تیکت <b>#{ticket['id']}</b> ثبت شد. پاسخ ادمین در همین ربات ارسال می‌شود.",
        [[InlineKeyboardButton("مشاهده تیکت", callback_data=f"ticket_u:{ticket['id']}")], back("home")[0]],
    )
    return ConversationHandler.END


def _ticket_detail_text(ticket: dict[str, Any], *, admin_view: bool = False) -> str:
    status = "🟢 باز" if ticket.get("status") == "open" else "🔴 بسته"
    lines = [
        f"🎫 <b>تیکت #{int(ticket.get('id', 0))}</b>",
        f"وضعیت: <b>{status}</b>",
        f"دسته: <b>{esc(ticket.get('category', 'general'))}</b> | اولویت: <b>{esc(ticket.get('priority', 'normal'))}</b>",
        f"در انتظار: <b>{'کاربر' if ticket.get('waiting_for') == 'user' else 'ادمین' if ticket.get('waiting_for') == 'admin' else 'بسته'}</b>",
    ]
    if admin_view:
        lines.append(f"کاربر: <code>{esc(ticket.get('user_id'))}</code>")
        lines.append(
            f"مسئول: <code>{esc(ticket.get('assigned_admin') or 'تخصیص‌نیافته')}</code>"
            f" | SLA: <code>{esc(ticket.get('sla_due_at') or '-')}</code>"
        )
        note_count = len(internal_notes(load_db(), ticket.get("id", 0)))
        lines.append(f"یادداشت خصوصی: <b>{note_count}</b>")
    lines.append("")
    messages = ticket.get("messages", [])
    visible = messages[-8:]
    if len(messages) > len(visible):
        lines.append(f"… {len(messages) - len(visible)} پیام قدیمی‌تر نمایش داده نشده است.")
    for item in visible:
        sender = "👨‍💼 ادمین" if item.get("sender") == "admin" else "👤 کاربر"
        body = str(item.get("text") or "")
        if len(body) > 460:
            body = body[:457] + "…"
        attachment = _ticket_attachment_text(item.get("attachment"))
        suffix = f"\n{esc(attachment)}" if attachment else ""
        lines.append(f"<b>{sender}:</b> {esc(body)}{suffix}")
    return "\n\n".join(lines)[:3900]


def _ticket_user_rows(ticket: dict[str, Any]) -> list[list[InlineKeyboardButton]]:
    rows: list[list[InlineKeyboardButton]] = []
    if ticket.get("status") == "open":
        rows.append([InlineKeyboardButton("✍️ ارسال پاسخ", callback_data=f"ticket_u_reply:{ticket['id']}")])
    elif not ticket.get("satisfaction"):
        rows.append([
            InlineKeyboardButton("⭐ 1", callback_data=f"ticket_rate:{ticket['id']}:1"),
            InlineKeyboardButton("⭐ 3", callback_data=f"ticket_rate:{ticket['id']}:3"),
            InlineKeyboardButton("⭐ 5", callback_data=f"ticket_rate:{ticket['id']}:5"),
        ])
    return [*rows, *back("ticket_user_list")]


def _ticket_admin_rows(ticket: dict[str, Any]) -> list[list[InlineKeyboardButton]]:
    rows: list[list[InlineKeyboardButton]] = []
    if ticket.get("status") == "open":
        rows.append([
            InlineKeyboardButton("✍️ پاسخ", callback_data=f"ticket_a_reply:{ticket['id']}"),
            InlineKeyboardButton("⚡ پاسخ آماده", callback_data=f"ticket_canned_for:{ticket['id']}"),
        ])
        rows.append([
            InlineKeyboardButton("📝 یادداشت خصوصی", callback_data=f"ticket_note:{ticket['id']}"),
            InlineKeyboardButton("🔒 بستن", callback_data=f"ticket_a_close:{ticket['id']}"),
        ])
        rows.append([
            InlineKeyboardButton("⚡ فوری", callback_data=f"ticket_priority:{ticket['id']}:urgent"),
            InlineKeyboardButton("🔶 بالا", callback_data=f"ticket_priority:{ticket['id']}:high"),
            InlineKeyboardButton("👤 تخصیص به من", callback_data=f"ticket_assign_me:{ticket['id']}"),
        ])
    else:
        rows.append([InlineKeyboardButton("🔓 بازکردن دوباره", callback_data=f"ticket_a_open:{ticket['id']}")])
    rows.append([InlineKeyboardButton("📒 مشاهده یادداشت‌ها", callback_data=f"ticket_notes:{ticket['id']}")])
    return [*rows, *back("a_tickets")]


async def ticket_user_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    tickets = user_tickets(load_db(), query.from_user.id)
    if not tickets:
        await edit(query, "هنوز تیکتی ثبت نکرده‌اید.", back("u_support"))
        return
    rows = []
    for item in tickets[:30]:
        icon = "🟢" if item.get("status") == "open" else "🔴"
        rows.append([
            InlineKeyboardButton(
                f"{icon} تیکت #{item['id']} — {str(item.get('subject', 'پشتیبانی'))[:28]}",
                callback_data=f"ticket_u:{item['id']}",
            )
        ])
    rows += back("u_support")
    await edit(query, "📋 <b>تیکت‌های من</b>", rows)


async def ticket_user_detail(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    ticket_id = query.data.split(":", 1)[1]
    ticket = find_ticket(load_db(), ticket_id)
    if not ticket or str(ticket.get("user_id")) != str(query.from_user.id):
        await query.answer("تیکت پیدا نشد.", show_alert=True)
        return
    await query.answer()
    await edit(query, _ticket_detail_text(ticket), _ticket_user_rows(ticket))


async def ticket_user_reply_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    ticket_id = int(query.data.split(":", 1)[1])
    ticket = find_ticket(load_db(), ticket_id)
    if not ticket or str(ticket.get("user_id")) != str(query.from_user.id) or ticket.get("status") != "open":
        await query.answer("این تیکت برای پاسخ‌دادن در دسترس نیست.", show_alert=True)
        return ConversationHandler.END
    await query.answer()
    context.user_data["ticket_user_reply_id"] = ticket_id
    await edit(
        query,
        f"پاسخ، تصویر، فایل، ویدئو یا پیام صوتی خود را برای تیکت <b>#{ticket_id}</b> ارسال کنید:",
        back(f"ticket_u:{ticket_id}"),
    )
    return TICKET_USER_REPLY


async def ticket_user_reply_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    ticket_id = context.user_data.pop("ticket_user_reply_id", None)
    if not ticket_id:
        await reply(update, "❌ فرایند پاسخ منقضی شده است.", back("u_support"))
        return ConversationHandler.END
    try:
        body, attachment = _ticket_body_and_attachment(update.effective_message)
        ticket = with_db(
            lambda db: append_ticket_message(
                db,
                ticket_id,
                "user",
                update.effective_user.id,
                body,
                attachment=attachment,
            )
        )
    except (ValueError, PermissionError) as exc:
        await reply(update, f"❌ {esc(exc)}", back("u_support"))
        return ConversationHandler.END
    attach_text = _ticket_attachment_text(attachment)
    admin_text = (
        f"💬 <b>پاسخ جدید در تیکت #{ticket_id}</b>\n"
        f"کاربر: <code>{update.effective_user.id}</code>\n"
        f"{esc(attach_text)}\n\n{esc(body[:3200])}"
    )
    rows = [[InlineKeyboardButton("مشاهده و پاسخ", callback_data=f"ticket_a:{ticket_id}")]]
    for admin_id in _admin_ids_for_permission(PERMISSION_TICKETS):
        try:
            media_sent = False
            if attachment:
                media_caption = (
                    f"💬 <b>پاسخ جدید در تیکت #{ticket_id}</b>\n"
                    f"کاربر: <code>{update.effective_user.id}</code>\n\n"
                    f"{esc(body[:800])}"
                )
                media_sent = await _send_ticket_attachment(
                    context,
                    attachment,
                    admin_id,
                    caption=media_caption,
                    rows=rows,
                )
            if not media_sent:
                await _telegram_request_with_button_fallback(
                    context.bot.send_message,
                    admin_id,
                    admin_text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=InlineKeyboardMarkup(rows),
                )
        except TelegramError:
            logger.warning("Could not notify admin %s about ticket reply %s", admin_id, ticket_id)
    await reply(
        update,
        "✅ پاسخ شما ثبت و برای ادمین ارسال شد.",
        [[InlineKeyboardButton("بازگشت به تیکت", callback_data=f"ticket_u:{ticket['id']}")]],
    )
    return ConversationHandler.END


async def a_tickets(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_TICKETS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    tickets = admin_tickets(load_db())
    open_rows = [item for item in tickets if item.get("status") == "open"]
    rows: list[list[InlineKeyboardButton]] = []
    for item in open_rows[:30]:
        rows.append([
            InlineKeyboardButton(
                f"🟢 #{item['id']} | کاربر {item.get('user_id')} | {str(item.get('subject', ''))[:22]}",
                callback_data=f"ticket_a:{item['id']}",
            )
        ])
    if not rows:
        rows.append([InlineKeyboardButton("تیکت بازی وجود ندارد", callback_data="a_tickets")])
    closed_count = len(tickets) - len(open_rows)
    if closed_count:
        rows.append([InlineKeyboardButton(f"🔴 تیکت‌های بسته ({closed_count})", callback_data="a_tickets_closed")])
    rows.append([InlineKeyboardButton("⚡ مدیریت پاسخ‌های آماده", callback_data="ticket_canned")])
    rows += back("admin_home")
    await edit(
        query,
        f"🎫 <b>مدیریت تیکت‌ها</b>\n\nباز: <b>{len(open_rows)}</b> | کل: <b>{len(tickets)}</b>",
        rows,
    )
    return ConversationHandler.END


async def ticket_admin_closed_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_TICKETS):
        return
    query = update.callback_query
    await query.answer()
    closed = admin_tickets(load_db(), status="closed")
    rows = [
        [
            InlineKeyboardButton(
                f"🔴 #{item['id']} | کاربر {item.get('user_id')} | {str(item.get('subject', ''))[:22]}",
                callback_data=f"ticket_a:{item['id']}",
            )
        ]
        for item in closed[:30]
    ]
    rows += back("a_tickets")
    await edit(query, f"🔴 <b>تیکت‌های بسته</b>\n\nتعداد: <b>{len(closed)}</b>", rows)


async def ticket_admin_detail(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_TICKETS):
        return
    query = update.callback_query
    ticket_id = query.data.split(":", 1)[1]
    ticket = find_ticket(load_db(), ticket_id)
    if not ticket:
        await query.answer("تیکت پیدا نشد.", show_alert=True)
        return
    await query.answer()
    await edit(query, _ticket_detail_text(ticket, admin_view=True), _ticket_admin_rows(ticket))


async def ticket_priority_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_TICKETS):
        return
    query = update.callback_query
    _, ticket_id, priority = query.data.split(":", 2)
    ticket = with_db(lambda db: set_ticket_priority(db, ticket_id, priority))
    await query.answer("اولویت بروزرسانی شد")
    await edit(query, _ticket_detail_text(ticket, admin_view=True), _ticket_admin_rows(ticket))


async def ticket_assign_me_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_TICKETS):
        return
    query = update.callback_query
    ticket_id = query.data.split(":", 1)[1]
    ticket = with_db(lambda db: assign_ticket(db, ticket_id, query.from_user.id))
    await query.answer("تیکت به شما تخصیص یافت")
    await edit(query, _ticket_detail_text(ticket, admin_view=True), _ticket_admin_rows(ticket))


async def ticket_rate_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    _, ticket_id, score = query.data.split(":", 2)
    try:
        with_db(lambda db: set_ticket_satisfaction(db, ticket_id, query.from_user.id, int(score)))
    except (ValueError, PermissionError) as exc:
        await query.answer(str(exc), show_alert=True)
        return
    ticket = find_ticket(load_db(), ticket_id)
    await query.answer("ممنون از بازخورد شما ⭐", show_alert=True)
    if ticket:
        await edit(query, _ticket_detail_text(ticket), _ticket_user_rows(ticket))


async def ticket_admin_reply_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_TICKETS):
        return ConversationHandler.END
    query = update.callback_query
    ticket_id = int(query.data.split(":", 1)[1])
    ticket = find_ticket(load_db(), ticket_id)
    if not ticket or ticket.get("status") != "open":
        await query.answer("تیکت باز پیدا نشد.", show_alert=True)
        return ConversationHandler.END
    await query.answer()
    context.user_data["ticket_admin_reply_id"] = ticket_id
    await edit(
        query,
        f"پاسخ ادمین، تصویر، فایل، ویدئو یا پیام صوتی را برای تیکت <b>#{ticket_id}</b> ارسال کنید:",
        back(f"ticket_a:{ticket_id}"),
    )
    return TICKET_ADMIN_REPLY


async def ticket_admin_reply_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_TICKETS):
        return ConversationHandler.END
    ticket_id = context.user_data.pop("ticket_admin_reply_id", None)
    if not ticket_id:
        await reply(update, "❌ فرایند پاسخ منقضی شده است.", back("a_tickets"))
        return ConversationHandler.END
    try:
        body, attachment = _ticket_body_and_attachment(update.effective_message)
        ticket = with_db(
            lambda db: append_ticket_message(
                db,
                ticket_id,
                "admin",
                update.effective_user.id,
                body,
                attachment=attachment,
            )
        )
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}", back("a_tickets"))
        return ConversationHandler.END
    with_db(lambda db: audit(db, update.effective_user.id, "ticket_reply", str(ticket_id)))
    user_id = int(ticket["user_id"])
    user_rows = [[InlineKeyboardButton("مشاهده تیکت", callback_data=f"ticket_u:{ticket_id}")]]
    try:
        # Direct support replies are transactional. They must not be suppressed
        # by optional notification preferences because the user opened the ticket.
        media_sent = False
        if attachment:
            media_caption = f"💬 <b>پاسخ ادمین به تیکت #{ticket_id}</b>\n\n{esc(body[:820])}"
            media_sent = await _send_ticket_attachment(
                context,
                attachment,
                user_id,
                caption=media_caption,
                rows=user_rows,
            )
        if not media_sent:
            fallback_note = "\n\n⚠️ پیوست در تیکت ذخیره شد اما ارسال مستقیم فایل ناموفق بود." if attachment else ""
            await _telegram_request_with_button_fallback(
                context.bot.send_message,
                user_id,
                f"💬 <b>پاسخ ادمین به تیکت #{ticket_id}</b>\n\n{esc(body[:3100])}{fallback_note}",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(user_rows),
            )
        elif len(body) > 820:
            await _telegram_request_with_button_fallback(
                context.bot.send_message,
                user_id,
                f"ادامه پاسخ تیکت <b>#{ticket_id}</b>:\n\n{esc(body[820:3900])}",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(user_rows),
            )
    except TelegramError:
        logger.warning("Could not notify user %s about ticket %s", ticket.get("user_id"), ticket_id)
    await reply(
        update,
        "✅ پاسخ ارسال شد.",
        [[InlineKeyboardButton("بازگشت به تیکت", callback_data=f"ticket_a:{ticket_id}")]],
    )
    return ConversationHandler.END


async def ticket_note_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_TICKETS):
        return ConversationHandler.END
    query = update.callback_query
    ticket_id = int(query.data.split(":", 1)[1])
    if not find_ticket(load_db(), ticket_id):
        await query.answer("تیکت پیدا نشد", show_alert=True)
        return ConversationHandler.END
    context.user_data["ticket_note_id"] = ticket_id
    await query.answer()
    await edit(
        query,
        f"📝 یادداشت خصوصی تیکت <b>#{ticket_id}</b> را ارسال کنید. این متن برای کاربر نمایش داده نمی‌شود.",
        back(f"ticket_a:{ticket_id}"),
    )
    return TICKET_INTERNAL_NOTE_INPUT


async def ticket_note_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_TICKETS):
        return ConversationHandler.END
    ticket_id = context.user_data.pop("ticket_note_id", None)
    if not ticket_id:
        await reply(update, "❌ فرایند یادداشت منقضی شده است.", back("a_tickets"))
        return ConversationHandler.END
    try:
        note = with_db(
            lambda db: add_internal_note(
                db,
                ticket_id,
                update.effective_user.id,
                update.effective_message.text or "",
            )
        )
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}", back(f"ticket_a:{ticket_id}"))
        return ConversationHandler.END
    with_db(lambda db: audit(db, update.effective_user.id, "ticket_internal_note", str(ticket_id)))
    await reply(
        update,
        f"✅ یادداشت خصوصی ثبت شد.\n\n{esc(note['text'][:1000])}",
        [[InlineKeyboardButton("بازگشت به تیکت", callback_data=f"ticket_a:{ticket_id}")]],
    )
    return ConversationHandler.END


async def ticket_notes_view(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_TICKETS):
        return
    query = update.callback_query
    ticket_id = int(query.data.split(":", 1)[1])
    rows = internal_notes(load_db(), ticket_id)
    lines = [f"📒 <b>یادداشت‌های خصوصی تیکت #{ticket_id}</b>", ""]
    if not rows:
        lines.append("یادداشتی ثبت نشده است.")
    for item in rows[-20:]:
        lines.append(
            f"• ادمین <code>{esc(item.get('admin_id'))}</code> — {display_dt(item.get('created_at'))}\n"
            f"{esc(item.get('text'))}"
        )
    await query.answer()
    await edit(query, "\n\n".join(lines)[:3900], back(f"ticket_a:{ticket_id}"))


async def ticket_canned_panel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_TICKETS):
        return
    query = update.callback_query
    await query.answer()
    replies = canned_replies(load_db(), active_only=False)
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton("➕ افزودن پاسخ آماده", callback_data="ticket_canned_add")]
    ]
    lines = ["⚡ <b>پاسخ‌های آماده پشتیبانی</b>", ""]
    if not replies:
        lines.append("هنوز پاسخی ثبت نشده است.")
    for item in replies[:50]:
        active = bool(item.get("active", True))
        lines.append(f"{'✅' if active else '⛔️'} #{item['id']} — {esc(item.get('title'))}")
        rows.append([
            InlineKeyboardButton(
                f"{'⛔️ غیرفعال' if active else '✅ فعال'} #{item['id']}",
                callback_data=f"ticket_canned_toggle:{item['id']}",
            ),
            InlineKeyboardButton("🗑 حذف", callback_data=f"ticket_canned_delete:{item['id']}"),
        ])
    rows += back("a_tickets")
    await edit(query, "\n".join(lines), rows)


async def ticket_canned_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_TICKETS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    await edit(
        query,
        "پاسخ آماده را با این قالب ارسال کنید:\n<code>عنوان | متن کامل پاسخ</code>",
        back("ticket_canned"),
    )
    return TICKET_CANNED_REPLY_INPUT


async def ticket_canned_add_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_TICKETS):
        return ConversationHandler.END
    raw = str(update.effective_message.text or "")
    if "|" not in raw:
        await reply(update, "❌ قالب صحیح: عنوان | متن پاسخ", back("ticket_canned"))
        return TICKET_CANNED_REPLY_INPUT
    title, text = (part.strip() for part in raw.split("|", 1))
    try:
        item = with_db(lambda db: create_canned_reply(db, title, text, update.effective_user.id))
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}", back("ticket_canned"))
        return TICKET_CANNED_REPLY_INPUT
    with_db(lambda db: audit(db, update.effective_user.id, "ticket_canned_add", str(item["id"])))
    await reply(update, f"✅ پاسخ آماده «{esc(item['title'])}» ثبت شد.", back("ticket_canned"))
    return ConversationHandler.END


async def ticket_canned_toggle_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_TICKETS):
        return
    query = update.callback_query
    reply_id = query.data.split(":", 1)[1]
    try:
        item = with_db(lambda db: toggle_canned_reply(db, reply_id))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await query.answer("فعال شد" if item.get("active") else "غیرفعال شد")
    await ticket_canned_panel(update, context)


async def ticket_canned_delete_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_TICKETS):
        return
    query = update.callback_query
    reply_id = query.data.split(":", 1)[1]
    item = with_db(lambda db: delete_canned_reply(db, reply_id))
    if not item:
        await query.answer("پاسخ پیدا نشد", show_alert=True)
        return
    with_db(lambda db: audit(db, query.from_user.id, "ticket_canned_delete", str(reply_id)))
    await query.answer("حذف شد")
    await ticket_canned_panel(update, context)


async def ticket_canned_for_ticket(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_TICKETS):
        return
    query = update.callback_query
    ticket_id = int(query.data.split(":", 1)[1])
    ticket = find_ticket(load_db(), ticket_id)
    if not ticket or ticket.get("status") != "open":
        await query.answer("تیکت باز پیدا نشد", show_alert=True)
        return
    replies = canned_replies(load_db())
    rows = [
        [InlineKeyboardButton(str(item.get("title"))[:40], callback_data=f"ticket_canned_use:{ticket_id}:{item['id']}")]
        for item in replies[:50]
    ]
    if not rows:
        rows.append([InlineKeyboardButton("➕ ساخت پاسخ آماده", callback_data="ticket_canned_add")])
    rows += back(f"ticket_a:{ticket_id}")
    await query.answer()
    await edit(query, f"⚡ <b>انتخاب پاسخ آماده برای تیکت #{ticket_id}</b>", rows)


async def ticket_canned_use_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_TICKETS):
        return
    query = update.callback_query
    _, ticket_id, reply_id = query.data.split(":", 2)
    db = load_db()
    item = find_canned_reply(db, reply_id)
    ticket = find_ticket(db, ticket_id)
    if not item or not item.get("active", True) or not ticket or ticket.get("status") != "open":
        await query.answer("پاسخ یا تیکت در دسترس نیست", show_alert=True)
        return
    ticket = with_db(
        lambda database: append_ticket_message(
            database,
            ticket_id,
            "admin",
            query.from_user.id,
            str(item.get("text") or ""),
        )
    )
    with_db(lambda database: audit(database, query.from_user.id, "ticket_canned_use", f"{ticket_id}:{reply_id}"))
    try:
        if notification_allowed(load_db(), int(ticket["user_id"]), "support"):
            await _telegram_request_with_button_fallback(
                context.bot.send_message,
                int(ticket["user_id"]),
                f"💬 <b>پاسخ ادمین به تیکت #{ticket_id}</b>\n\n{esc(item.get('text'))}",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("مشاهده تیکت", callback_data=f"ticket_u:{ticket_id}")]]
                ),
            )
    except TelegramError:
        logger.warning("Could not deliver canned reply to ticket %s", ticket_id)
    await query.answer("پاسخ آماده ارسال شد", show_alert=True)
    await edit(query, _ticket_detail_text(ticket, admin_view=True), _ticket_admin_rows(ticket))


async def ticket_admin_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_TICKETS):
        return
    query = update.callback_query
    action, ticket_id = query.data.split(":", 1)
    existing = find_ticket(load_db(), ticket_id)
    if not existing:
        await query.answer("تیکت پیدا نشد.", show_alert=True)
        return
    await query.answer()
    status = "closed" if action == "ticket_a_close" else "open"
    ticket = with_db(lambda db: set_ticket_status(db, ticket_id, status))
    with_db(lambda db: audit(db, query.from_user.id, f"ticket_{status}", str(ticket_id)))
    try:
        label = "بسته شد" if status == "closed" else "دوباره باز شد"
        await _telegram_request_with_button_fallback(context.bot.send_message, int(ticket["user_id"]), f"🎫 تیکت #{ticket_id} توسط ادمین {label}.")
    except TelegramError:
        logger.warning("Could not notify user about ticket status %s", ticket_id)
    rows = []
    if ticket.get("status") == "open":
        rows.append([
            InlineKeyboardButton("✍️ پاسخ", callback_data=f"ticket_a_reply:{ticket['id']}"),
            InlineKeyboardButton("🔒 بستن", callback_data=f"ticket_a_close:{ticket['id']}"),
        ])
        rows.append([
            InlineKeyboardButton("⚡ فوری", callback_data=f"ticket_priority:{ticket['id']}:urgent"),
            InlineKeyboardButton("🔶 بالا", callback_data=f"ticket_priority:{ticket['id']}:high"),
            InlineKeyboardButton("👤 تخصیص به من", callback_data=f"ticket_assign_me:{ticket['id']}"),
        ])
    else:
        rows.append([InlineKeyboardButton("🔓 بازکردن دوباره", callback_data=f"ticket_a_open:{ticket['id']}")])
    rows += back("a_tickets")
    await edit(query, _ticket_detail_text(ticket, admin_view=True), rows)


async def u_faq(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    state = control_module_state(load_db(), "faq")
    faqs = search_faqs(load_db(), "", active_only=True, limit=40)
    if not faqs:
        await edit(query, "❓ هنوز سؤال متداول فعالی ثبت نشده است.", back("home"))
        return
    rows: list[list[InlineKeyboardButton]] = []
    if state.get("search", True):
        rows.append([InlineKeyboardButton("🔎 جستجو در سوالات", callback_data="faq_search")])
    categories: dict[str, list[dict[str, Any]]] = {}
    for item in faqs:
        categories.setdefault(str(item.get("category") or "عمومی"), []).append(item)
    for category, items in list(categories.items())[:12]:
        if state.get("categories", True):
            rows.append([InlineKeyboardButton(f"📁 {category}", callback_data="faq_noop")])
        rows.extend(
            [InlineKeyboardButton(f"❓ {str(item.get('q'))[:45]}", callback_data=f"faq:{item.get('id')}")]
            for item in items[:10]
        )
    rows += back("home")
    await edit(query, "❓ <b>سؤالات متداول</b>\nسؤال موردنظر را انتخاب یا جستجو کنید.", rows)


async def faq_search_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    await edit(query, "🔎 عبارت موردنظر را برای جستجو در سؤال و پاسخ ارسال کنید:", back("u_faq"))
    return FAQ_SEARCH_INPUT


async def faq_search_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query_text = str(update.effective_message.text or "").strip()
    rows_found = search_faqs(load_db(), query_text, active_only=True, limit=20)
    rows = [
        [InlineKeyboardButton(f"❓ {str(item.get('q'))[:45]}", callback_data=f"faq:{item.get('id')}")]
        for item in rows_found
    ]
    rows += back("u_faq")
    text = f"🔎 <b>نتایج جستجو برای:</b> {esc(query_text)}\n\n"
    text += f"تعداد نتیجه: <b>{len(rows_found)}</b>" if rows_found else "نتیجه‌ای پیدا نشد."
    await reply(update, text, rows)
    return ConversationHandler.END


async def faq_answer(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    faq_id = query.data.split(":", 1)[1]
    try:
        item = with_db(lambda db: record_faq_view(db, faq_id))
    except ValueError:
        await query.answer("سؤال پیدا نشد یا غیرفعال است.", show_alert=True)
        return
    await query.answer()
    question = str(item.get("q") or "")[:300]
    answer = str(item.get("a") or "")[:3300]
    state = control_module_state(load_db(), "faq")
    rows: list[list[InlineKeyboardButton]] = []
    if state.get("feedback", True):
        rows.append([
            InlineKeyboardButton("👍 مفید بود", callback_data=f"faq_vote:{item['id']}:yes"),
            InlineKeyboardButton("👎 مفید نبود", callback_data=f"faq_vote:{item['id']}:no"),
        ])
    rows += back("u_faq")
    await edit(
        query,
        f"❓ <b>{esc(question)}</b>\n\n💬 {esc(answer)}\n\n"
        f"📁 {esc(item.get('category') or 'عمومی')} | 👁 {int(item.get('views', 0) or 0)}",
        rows,
    )


async def faq_vote_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    _, faq_id, vote = query.data.split(":", 2)
    try:
        with_db(lambda db: record_faq_feedback(db, faq_id, query.from_user.id, vote == "yes"))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await query.answer("بازخورد شما ثبت شد", show_alert=True)
    with_db(lambda db: record_user_activity(db, query.from_user.id, "faq_feedback", f"{faq_id}:{vote}"))


async def faq_noop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer("برای مشاهده سؤال، یکی از موارد زیر دسته را انتخاب کنید.")


async def a_faq(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_FAQ):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    faqs = search_faqs(load_db(), "", active_only=False, limit=200)
    active_count = sum(bool(item.get("active", True)) for item in faqs)
    rows = [[InlineKeyboardButton("➕ افزودن سؤال متداول", callback_data="faq_add")]]
    for item in faqs[:60]:
        rows.append([
            InlineKeyboardButton(
                f"{'✅' if item.get('active', True) else '⛔️'} #{item.get('id')} — {str(item.get('q'))[:30]}",
                callback_data=f"faq_manage:{item.get('id')}",
            )
        ])
    rows += back("admin_home")
    await edit(
        query,
        "❓ <b>مدیریت کامل سوالات متداول</b>\n\n"
        f"کل: <b>{len(faqs)}</b> | فعال: <b>{active_count}</b> | غیرفعال: <b>{len(faqs)-active_count}</b>",
        rows,
    )
    return ConversationHandler.END


async def faq_manage(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_FAQ):
        return
    query = update.callback_query
    item = find_faq(load_db(), query.data.split(":", 1)[1])
    if not item:
        await query.answer("سؤال پیدا نشد", show_alert=True)
        return
    await query.answer()
    rows = [
        [
            InlineKeyboardButton("✏️ ویرایش", callback_data=f"faq_edit:{item['id']}"),
            InlineKeyboardButton("⛔️ غیرفعال" if item.get("active", True) else "✅ فعال", callback_data=f"faq_toggle:{item['id']}"),
        ],
        [InlineKeyboardButton("🗑 حذف", callback_data=f"faq_delete:{item['id']}")],
        *back("a_faq"),
    ]
    await edit(
        query,
        f"❓ <b>مدیریت FAQ #{item['id']}</b>\n\n"
        f"سؤال: {esc(item.get('q'))}\n\nپاسخ: {esc(item.get('a'))}\n\n"
        f"دسته: <b>{esc(item.get('category') or 'عمومی')}</b>\n"
        f"وضعیت: <b>{'فعال' if item.get('active', True) else 'غیرفعال'}</b>\n"
        f"👁 {int(item.get('views', 0) or 0)} | 👍 {int(item.get('helpful', 0) or 0)} | 👎 {int(item.get('not_helpful', 0) or 0)}",
        rows,
    )


async def faq_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_FAQ):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    context.user_data.pop("faq_question", None)
    await edit(query, "متن سؤال متداول را ارسال کنید:", back("a_faq"))
    return FAQ_ADD_QUESTION


async def faq_add_question(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_FAQ):
        return ConversationHandler.END
    question = (update.effective_message.text or "").strip()
    if not question:
        await reply(update, "❌ سؤال نمی‌تواند خالی باشد.")
        return FAQ_ADD_QUESTION
    context.user_data["faq_question"] = question[:300]
    await reply(update, "پاسخ را ارسال کنید. برای تعیین دسته بنویسید: <code>نام دسته | متن پاسخ</code>", back("a_faq"))
    return FAQ_ADD_ANSWER


async def faq_add_answer(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_FAQ):
        return ConversationHandler.END
    question = context.user_data.pop("faq_question", None)
    if not question:
        await reply(update, "❌ فرایند افزودن سؤال منقضی شده است.", back("a_faq"))
        return ConversationHandler.END
    raw = str(update.effective_message.text or "").strip()
    category, answer = ("عمومی", raw)
    if "|" in raw:
        category, answer = (part.strip() for part in raw.split("|", 1))
    try:
        item = with_db(lambda db: create_faq(db, question, answer, category=category))
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}", back("a_faq"))
        return ConversationHandler.END
    with_db(lambda db: audit(db, update.effective_user.id, "faq_add", str(item["id"])))
    await reply(update, f"✅ سؤال متداول <b>#{item['id']}</b> اضافه شد.", back("a_faq"))
    return ConversationHandler.END


async def faq_edit_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_FAQ):
        return ConversationHandler.END
    query = update.callback_query
    faq_id = query.data.split(":", 1)[1]
    item = find_faq(load_db(), faq_id)
    if not item:
        await query.answer("سؤال پیدا نشد", show_alert=True)
        return ConversationHandler.END
    context.user_data["faq_edit_id"] = int(faq_id)
    await query.answer()
    await edit(
        query,
        "اطلاعات جدید را با قالب زیر ارسال کنید:\n"
        "<code>سؤال | پاسخ | دسته‌بندی</code>\n\n"
        "هر سه قسمت الزامی است.",
        back(f"faq_manage:{faq_id}"),
    )
    return FAQ_EDIT_INPUT


async def faq_edit_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_FAQ):
        return ConversationHandler.END
    faq_id = context.user_data.get("faq_edit_id")
    parts = [part.strip() for part in str(update.effective_message.text or "").split("|", 2)]
    if len(parts) != 3 or not all(parts):
        await reply(update, "❌ قالب صحیح: سؤال | پاسخ | دسته‌بندی")
        return FAQ_EDIT_INPUT
    try:
        item = with_db(lambda db: update_faq(db, faq_id, question=parts[0], answer=parts[1], category=parts[2]))
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}", back("a_faq"))
        return ConversationHandler.END
    context.user_data.pop("faq_edit_id", None)
    with_db(lambda db: audit(db, update.effective_user.id, "faq_edit", str(item["id"])))
    await reply(update, f"✅ FAQ #{item['id']} ویرایش شد.", back(f"faq_manage:{item['id']}"))
    return ConversationHandler.END


async def faq_toggle_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_FAQ):
        return
    query = update.callback_query
    faq_id = query.data.split(":", 1)[1]
    try:
        item = with_db(lambda db: toggle_faq(db, faq_id))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    with_db(lambda db: audit(db, query.from_user.id, "faq_toggle", f"{faq_id}:{item.get('active')}"))
    await query.answer("فعال شد" if item.get("active") else "غیرفعال شد")
    await faq_manage(update, context)


async def faq_delete_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_FAQ):
        return
    query = update.callback_query
    faq_id = query.data.split(":", 1)[1]
    item = with_db(lambda db: delete_faq(db, faq_id))
    if not item:
        await query.answer("سؤال پیدا نشد.", show_alert=True)
        return
    await query.answer("حذف شد")
    with_db(lambda db: audit(db, query.from_user.id, "faq_delete", str(faq_id)))
    # Render directly to avoid answering the same callback twice.
    faqs = search_faqs(load_db(), "", active_only=False, limit=200)
    rows = [[InlineKeyboardButton("➕ افزودن سؤال متداول", callback_data="faq_add")]]
    rows.extend([
        [InlineKeyboardButton(
            f"{'✅' if faq.get('active', True) else '⛔️'} #{faq.get('id')} — {str(faq.get('q'))[:30]}",
            callback_data=f"faq_manage:{faq.get('id')}",
        )]
        for faq in faqs[:60]
    ])
    rows += back("admin_home")
    await edit(query, f"✅ حذف شد. تعداد باقی‌مانده: <b>{len(faqs)}</b>", rows)

# ───────────────────────────── User contests ─────────────────────────────────
async def u_contests(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    rows = with_webapp(
        [
            [InlineKeyboardButton("🎯 پیش‌بینی قیمت", callback_data="contest_price")],
            [InlineKeyboardButton("📊 مسابقه چارت", callback_data="contest_chart")],
            [InlineKeyboardButton("🕯 مسابقه کندل", callback_data="contest_candle")],
            back("home")[0],
        ]
    )
    await edit(query, "🎯 <b>مسابقه‌ها</b>", rows)
    return ConversationHandler.END


async def contest_price_join(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    contest = with_db(get_open_price_contest)
    if not contest:
        await edit(query, "❌ مسابقه قیمت فعالی وجود ندارد.", back("u_contests"))
        return ConversationHandler.END
    caption = (
        "🎯 <b>مسابقه پیش‌بینی قیمت</b>\n"
        f"{esc(contest.get('question')) + chr(10) if contest.get('question') else ''}"
        f"📌 نماد: <b>{esc(contest.get('symbol'))}</b>\n"
        f"⏰ پایان: <b>{display_dt(contest.get('ends_at'))}</b>\n\n"
        f"نزدیک‌ترین پاسخ <b>{int(contest.get('reward_points', 5))}</b> امتیاز دریافت می‌کند. قیمت پیش‌بینی‌شده را ارسال کنید:"
    )
    if contest.get("photo_file_id"):
        await _telegram_request_with_button_fallback(query.message.reply_photo, contest["photo_file_id"], caption=caption, parse_mode=ParseMode.HTML)
        await edit(query, "📩 جزئیات مسابقه ارسال شد؛ اکنون عدد پیش‌بینی را بفرستید.", back("u_contests"))
    else:
        await edit(query, caption, back("u_contests"))
    return PRICE_GUESS


async def contest_price_guess(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not rate_limit_allow(update.effective_user.id, "price_guess", 2):
        await reply(update, "⏳ لطفاً کمی صبر کنید.")
        return PRICE_GUESS
    try:
        guess = parse_finite_float(update.message.text, positive=True)
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return PRICE_GUESS
    result = with_db(lambda db: add_price_guess(db, update.effective_user.id, guess))
    messages = {
        "OK": f"✅ پیش‌بینی <b>{guess}</b> ثبت شد.",
        "NO_ACTIVE": "❌ مسابقه فعال نیست یا زمان آن تمام شده است.",
        "ALREADY": "⚠️ قبلاً در این مسابقه پاسخ ثبت کرده‌اید.",
    }
    await reply(update, messages.get(result, "❌ ثبت پاسخ انجام نشد."), back("u_contests"))
    return ConversationHandler.END


async def contest_chart_join(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    contest = with_db(get_open_chart_contest)
    if not contest:
        await edit(query, "❌ مسابقه چارت فعالی وجود ندارد.", back("u_contests"))
        return ConversationHandler.END
    rows = [
        [
            InlineKeyboardButton("📈 صعودی", callback_data="chart_answer:UP"),
            InlineKeyboardButton("📉 نزولی", callback_data="chart_answer:DOWN"),
            InlineKeyboardButton("➡️ خنثی", callback_data="chart_answer:FLAT"),
        ],
        back("u_contests")[0],
    ]
    text = (
        f"📊 <b>مسابقه چارت</b>\n{esc(contest.get('question'))}\n"
        f"⏰ پایان: {display_dt(contest.get('ends_at'))}\n"
        f"🏆 امتیاز پاسخ صحیح: <b>{int(contest.get('reward_points', 5))}</b>"
    )
    if contest.get("photo_file_id"):
        await _telegram_request_with_button_fallback(query.message.reply_photo, 
            contest["photo_file_id"], caption=text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(rows)
        )
        await edit(query, "📩 سؤال مسابقه ارسال شد.", back("u_contests"))
    else:
        await edit(query, text, rows)
    return ConversationHandler.END


async def chart_answer(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not rate_limit_allow(query.from_user.id, "chart_answer", 2):
        await query.answer("لطفاً کمی صبر کنید.", show_alert=False)
        return
    await query.answer()
    choice = query.data.split(":", 1)[1]
    result = with_db(lambda db: add_chart_answer(db, query.from_user.id, choice))
    messages = {
        "OK": f"✅ پاسخ <b>{esc(choice)}</b> ثبت شد.",
        "ALREADY": "⚠️ قبلاً پاسخ ثبت کرده‌اید.",
        "NO_ACTIVE": "❌ مسابقه فعال نیست یا زمان آن تمام شده است.",
        "INVALID": "❌ پاسخ نامعتبر است.",
    }
    await edit(query, messages.get(result, "❌ ثبت پاسخ انجام نشد."), back("u_contests"))


async def contest_candle_join(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    contest = with_db(get_open_candle_contest)
    if not contest:
        await edit(query, "❌ مسابقه کندل فعالی وجود ندارد.", back("u_contests"))
        return ConversationHandler.END
    rewards = contest.get("reward_by_rank", {"1": 5, "2": 3, "3": 1})
    await edit(
        query,
        f"🕯 <b>مسابقه کندل</b>\n⏰ پایان: {display_dt(contest.get('ends_at'))}\n"
        f"🏆 امتیازها: اول {int(rewards.get('1', 5))}، دوم {int(rewards.get('2', 3))}، سوم {int(rewards.get('3', 1))}\n"
        "قیمت بسته‌شدن را ارسال کنید:",
        back("u_contests"),
    )
    return CANDLE_GUESS


async def candle_guess(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not rate_limit_allow(update.effective_user.id, "candle_guess", 2):
        await reply(update, "⏳ لطفاً کمی صبر کنید.")
        return CANDLE_GUESS
    try:
        guess = parse_finite_float(update.message.text, positive=True)
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return CANDLE_GUESS
    result = with_db(lambda db: add_candle_guess(db, update.effective_user.id, guess))
    messages = {
        "OK": f"✅ پیش‌بینی <b>{guess}</b> ثبت شد.",
        "ALREADY": "⚠️ قبلاً پاسخ ثبت کرده‌اید.",
        "NO_ACTIVE": "❌ مسابقه فعال نیست یا زمان آن تمام شده است.",
    }
    await reply(update, messages.get(result, "❌ ثبت پاسخ انجام نشد."), back("u_contests"))
    return ConversationHandler.END



def _activity_descriptor(update: Update) -> tuple[str, str, dict[str, Any]]:
    if update.callback_query:
        data = str(update.callback_query.data or "unknown")[:120]
        return f"callback:{data}", "callback", {"callback_data": data}
    message = update.effective_message
    if not message:
        return "update:unknown", "telegram", {}
    text = str(message.text or "")
    if text.startswith("/"):
        command = text.split(maxsplit=1)[0].split("@", 1)[0][:80]
        return f"command:{command}", "command", {}
    if message.photo:
        return "message:photo", "message", {}
    if message.document:
        return "message:document", "message", {"mime_type": str(message.document.mime_type or "")[:80]}
    if message.video:
        return "message:video", "message", {}
    if message.voice:
        return "message:voice", "message", {}
    if text:
        return "message:text", "message", {"length": len(text)}
    return "message:other", "message", {}


async def user_activity_guard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    metric_increment("updates_total")
    if update.callback_query:
        metric_increment("callback_queries_total")
    elif update.effective_message:
        metric_increment("messages_total")
    user = update.effective_user
    if not user or _is_any_admin(user.id):
        return
    action, source, metadata = _activity_descriptor(update)

    def mutate(db: dict[str, Any]) -> None:
        register_user(db, user)
        record_user_activity(db, user.id, action, source=source, metadata=metadata)

    with_db(mutate)


async def banned_guard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or _is_any_admin(user.id):
        return
    ban = active_ban(load_db(), user.id)
    if not ban:
        return
    text = "🚫 دسترسی شما به ربات مسدود شده است."
    if ban.get("reason"):
        text += f"\nدلیل: {esc(ban['reason'])}"
    if ban.get("expires_at"):
        text += f"\nپایان محدودیت: {display_dt(ban['expires_at'])}"
    if update.callback_query:
        await update.callback_query.answer("دسترسی شما مسدود است.", show_alert=True)
    elif update.effective_message:
        await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML)
    raise ApplicationHandlerStop


async def _user_has_required_membership(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
    db = load_db()
    settings = get_channel_management(
        db,
        public_channel_id=SETTINGS.public_channel_id,
        private_channel_id=SETTINGS.private_channel_id,
    ).get("force_join", {})
    if not settings.get("enabled"):
        return True
    channel_id = int(settings.get("channel_id", 0) or 0)
    if not channel_id:
        logger.error("Force join is enabled without a channel_id; access is left open")
        return True
    cache = context.application.bot_data.setdefault("force_join_cache", {})
    cached = cache.get(str(user_id))
    now = utc_now()
    if isinstance(cached, dict):
        checked_at = parse_dt(cached.get("checked_at"))
        if checked_at and checked_at > now - timedelta(seconds=120):
            return bool(cached.get("member"))
    try:
        member = await context.bot.get_chat_member(channel_id, user_id)
        member_status = str(member.status)
        allowed = member_status in {"creator", "owner", "administrator", "member"}
        if member_status == "restricted":
            allowed = bool(getattr(member, "is_member", False))
    except BadRequest as exc:
        detail = str(exc).lower()
        if any(token in detail for token in ("user not found", "participant_id_invalid", "member not found")):
            allowed = False
        else:
            logger.exception("Could not verify mandatory channel membership for %s", user_id)
            # Configuration or a temporary Telegram issue must not lock every user out.
            return True
    except TelegramError:
        logger.exception("Could not verify mandatory channel membership for %s", user_id)
        # A temporary Telegram outage must not lock every user out of the bot.
        return True
    cache[str(user_id)] = {"member": allowed, "checked_at": utc_iso(now)}
    return allowed


def _force_join_prompt() -> tuple[str, list[list[InlineKeyboardButton]]]:
    settings = get_channel_management(
        load_db(),
        public_channel_id=SETTINGS.public_channel_id,
        private_channel_id=SETTINGS.private_channel_id,
    ).get("force_join", {})
    title = esc(settings.get("title") or "کانال رسمی")
    link = str(settings.get("invite_link") or "").strip()
    rows: list[list[InlineKeyboardButton]] = []
    if link:
        rows.append([InlineKeyboardButton(f"📢 عضویت در {title}", url=link)])
    rows.append([InlineKeyboardButton("✅ عضو شدم؛ بررسی کن", callback_data="force_join_check")])
    return (
        "🔒 <b>عضویت در کانال الزامی است</b>\n\n"
        f"برای استفاده از امکانات ربات ابتدا عضو <b>{title}</b> شوید و سپس دکمه بررسی را بزنید.",
        rows,
    )


async def force_join_guard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    chat = update.effective_chat
    if not user or not chat or chat.type != "private" or _is_any_admin(user.id):
        return
    if update.callback_query and str(update.callback_query.data or "") == "force_join_check":
        return
    if update.effective_message and str(update.effective_message.text or "").startswith("/start"):
        return
    if await _user_has_required_membership(context, user.id):
        return
    register_current_user(update)
    text, rows = _force_join_prompt()
    if update.callback_query:
        await update.callback_query.answer("ابتدا عضو کانال شوید.", show_alert=True)
        try:
            await edit(update.callback_query, text, rows)
        except TelegramError:
            pass
    elif update.effective_message:
        await reply(update, text, rows)
    raise ApplicationHandlerStop


async def force_join_check(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    register_current_user(update)
    context.application.bot_data.setdefault("force_join_cache", {}).pop(str(query.from_user.id), None)
    if await _user_has_required_membership(context, query.from_user.id):
        await query.answer("عضویت تأیید شد ✅", show_alert=True)
        await edit(query, "✅ عضویت شما تأیید شد. اکنون می‌توانید از ربات استفاده کنید.", main_menu(query.from_user.id))
        return
    await query.answer("هنوز عضویت شما تأیید نشده است.", show_alert=True)
    text, rows = _force_join_prompt()
    await edit(query, text, rows)


async def a_users(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_USERS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    context.user_data["admin_user_search_mode"] = "users"
    await edit(query, "👥 آیدی عددی یا نام کاربری کاربر را وارد کنید:", back("admin_home"))
    return ADMIN_USER_SEARCH


async def a_crm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CRM):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    context.user_data["admin_user_search_mode"] = "crm"
    await edit(
        query,
        "🗂 <b>CRM کاربران</b>\n\n"
        "برای بازکردن پرونده، آیدی عددی یا نام کاربری را وارد کنید. همچنین می‌توانید از تقسیم خودکار مشتریان وارد گروه موردنظر شوید.",
        [
            [InlineKeyboardButton("🧩 تقسیم مشتریان", callback_data="a_crm_segments")],
            [InlineKeyboardButton("↩️ کاربران و CRM", callback_data="admin_cat:users")],
        ],
    )
    return ADMIN_USER_SEARCH


async def a_portfolio(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_PORTFOLIO):
        return
    query = update.callback_query
    await query.answer()
    summary = portfolio_admin_summary(load_db())
    text = (
        "📔 <b>مرکز مدیریت ژورنال و واچ‌لیست</b>\n\n"
        f"کاربران دارای واچ‌لیست: <b>{summary['watchlist_users']:,}</b>\n"
        f"کل نمادهای ذخیره‌شده: <b>{summary['watchlist_assets']:,}</b>\n"
        f"کاربران دارای ژورنال: <b>{summary['journal_users']:,}</b>\n"
        f"کل رکوردهای ژورنال: <b>{summary['journal_entries']:,}</b>\n"
        f"رکوردهای باز: <b>{summary['open_journal_entries']:,}</b>\n\n"
        "برای مشاهده و مدیریت جزئیات، کاربر را انتخاب کنید."
    )
    rows = [
        [InlineKeyboardButton("🔎 انتخاب کاربر", callback_data="portfolio_user_search")],
        [InlineKeyboardButton("⭐ تنظیمات واچ‌لیست", callback_data="ecc_mod:watchlists"), InlineKeyboardButton("📔 تنظیمات ژورنال", callback_data="ecc_mod:journal")],
        [InlineKeyboardButton("↩️ کاربران و CRM", callback_data="admin_cat:users")],
    ]
    await edit(query, text, rows)


def _portfolio_user_text(db: dict[str, Any], uid: str) -> str:
    user = db.get("users", {}).get(uid, {}) if isinstance(db.get("users", {}), dict) else {}
    watchlist = watchlist_for_user(db, uid)
    entries = journal_entries(db, uid, limit=5000)
    stats = journal_stats(db, uid)
    notes = db.get("journal_admin_notes", {}).get(uid, [])
    symbols = "، ".join(str(item.get("symbol")) for item in watchlist[:30]) or "ندارد"
    return (
        "📔 <b>پرونده ژورنال و واچ‌لیست کاربر</b>\n\n"
        f"کاربر: <b>{esc(user.get('first_name') or '-')}</b> | <code>{uid}</code>\n"
        f"نام کاربری: @{esc(user.get('username') or '-')}\n\n"
        f"⭐ واچ‌لیست ({len(watchlist)}): <code>{esc(symbols)}</code>\n\n"
        f"📔 رکوردها: <b>{stats['total']}</b> | باز: <b>{stats['open']}</b> | بسته: <b>{stats['closed']}</b>\n"
        f"برد: <b>{stats['wins']}</b> | باخت: <b>{stats['losses']}</b> | نرخ برد: <b>{stats['win_rate']:.1f}٪</b>\n"
        f"P/L تجمعی: <b>{stats['pnl_sum']:+.2f}٪</b> | افت بیشینه: <b>{stats['max_drawdown']:.2f}٪</b>\n"
        f"یادداشت ادمین: <b>{len(notes)}</b>\n\n"
        + "\n".join("• " + _journal_entry_line(row) for row in entries[:12])
    )[:3900]


def _portfolio_user_rows(db: dict[str, Any], uid: str) -> list[list[InlineKeyboardButton]]:
    watchlist = watchlist_for_user(db, uid)
    entries = journal_entries(db, uid, limit=30)
    rows: list[list[InlineKeyboardButton]] = []
    for item in watchlist[:12]:
        symbol = str(item.get("symbol") or "")
        rows.append([InlineKeyboardButton(f"🗑 حذف {symbol} از واچ‌لیست", callback_data=f"portfolio_wremove:{uid}:{symbol}")])
    for item in entries[:12]:
        buttons = [InlineKeyboardButton(f"🗑 ژورنال #{item['id']}", callback_data=f"portfolio_jdelete:{uid}:{item['id']}")]
        if item.get("status") == "open":
            buttons.insert(0, InlineKeyboardButton(f"📈 نتیجه #{item['id']}", callback_data=f"portfolio_result:{uid}:{item['id']}"))
        rows.append(buttons)
    rows.extend([
        [InlineKeyboardButton("📝 یادداشت خصوصی", callback_data=f"portfolio_note:{uid}"), InlineKeyboardButton("📦 خروجی CSV", callback_data=f"portfolio_export:{uid}")],
        [InlineKeyboardButton("🧹 پاک‌کردن واچ‌لیست", callback_data=f"portfolio_wclear:{uid}"), InlineKeyboardButton("🔄 بروزرسانی", callback_data=f"portfolio_user:{uid}")],
        [InlineKeyboardButton("↩️ مرکز ژورنال", callback_data="a_portfolio")],
    ])
    return rows


async def portfolio_user_search_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_PORTFOLIO):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    await edit(query, "🔎 آیدی عددی یا نام کاربری کاربر را وارد کنید:", [[InlineKeyboardButton("↩️ بازگشت", callback_data="a_portfolio")]])
    return PORTFOLIO_USER_INPUT


async def portfolio_user_search_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_PORTFOLIO):
        return ConversationHandler.END
    try:
        uid, _ = find_registered_user(load_db(), update.effective_message.text or "")
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return PORTFOLIO_USER_INPUT
    db = load_db()
    await reply(update, _portfolio_user_text(db, uid), _portfolio_user_rows(db, uid))
    return ConversationHandler.END


async def portfolio_user_view(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_PORTFOLIO):
        return
    query = update.callback_query
    uid = str(query.data or "").split(":", 1)[1]
    db = load_db()
    if uid not in db.get("users", {}):
        await query.answer("کاربر پیدا نشد", show_alert=True)
        return
    await query.answer()
    await edit(query, _portfolio_user_text(db, uid), _portfolio_user_rows(db, uid))


async def portfolio_watchlist_remove(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_PORTFOLIO):
        return
    query = update.callback_query
    _, uid, symbol = str(query.data or "").split(":", 2)
    deleted = with_db(lambda db: remove_watchlist_symbol(db, uid, symbol))
    if not deleted:
        await query.answer("نماد در واچ‌لیست نبود", show_alert=True)
        return
    with_db(lambda db: audit(db, query.from_user.id, "portfolio_watchlist_remove", f"{uid}:{symbol}"))
    await query.answer("نماد حذف شد")
    db = load_db()
    await edit(query, _portfolio_user_text(db, uid), _portfolio_user_rows(db, uid))


async def portfolio_watchlist_clear(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_PORTFOLIO):
        return
    query = update.callback_query
    uid = str(query.data or "").split(":", 1)[1]
    count = with_db(lambda db: clear_watchlist(db, uid))
    with_db(lambda db: audit(db, query.from_user.id, "portfolio_watchlist_clear", f"{uid}:{count}"))
    await query.answer(f"{count} نماد حذف شد", show_alert=True)
    db = load_db()
    await edit(query, _portfolio_user_text(db, uid), _portfolio_user_rows(db, uid))


async def portfolio_journal_delete(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_PORTFOLIO):
        return
    query = update.callback_query
    _, uid, entry_id = str(query.data or "").split(":", 2)
    deleted = with_db(lambda db: delete_journal_entry(db, uid, int(entry_id)))
    if deleted:
        with_db(lambda db: audit(db, query.from_user.id, "portfolio_journal_delete", f"{uid}:{entry_id}"))
    await query.answer("رکورد حذف شد" if deleted else "رکورد پیدا نشد", show_alert=not deleted)
    db = load_db()
    await edit(query, _portfolio_user_text(db, uid), _portfolio_user_rows(db, uid))


async def portfolio_journal_export(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_PORTFOLIO):
        return
    query = update.callback_query
    uid = str(query.data or "").split(":", 1)[1]
    await query.answer("در حال ساخت خروجی…")
    file_obj = io.BytesIO(journal_csv(load_db(), uid))
    file_obj.name = f"trade-journal-{uid}.csv"
    await query.message.reply_document(file_obj, caption=f"📔 خروجی ژورنال کاربر <code>{uid}</code>", parse_mode=ParseMode.HTML)
    with_db(lambda db: audit(db, query.from_user.id, "portfolio_journal_export", uid))


async def portfolio_note_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_PORTFOLIO):
        return ConversationHandler.END
    query = update.callback_query
    uid = str(query.data or "").split(":", 1)[1]
    context.user_data["portfolio_note_uid"] = uid
    await query.answer()
    await edit(query, "📝 یادداشت خصوصی ادمین را وارد کنید:", [[InlineKeyboardButton("↩️ انصراف", callback_data=f"portfolio_user:{uid}")]])
    return JOURNAL_ADMIN_NOTE_INPUT


async def portfolio_note_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_PORTFOLIO):
        return ConversationHandler.END
    uid = context.user_data.pop("portfolio_note_uid", None)
    if not uid:
        await reply(update, "❌ فرایند منقضی شده است.")
        return ConversationHandler.END
    try:
        note = with_db(lambda db: add_journal_admin_note(db, uid, update.effective_user.id, update.effective_message.text or ""))
    except ValueError as exc:
        context.user_data["portfolio_note_uid"] = uid
        await reply(update, f"❌ {esc(exc)}")
        return JOURNAL_ADMIN_NOTE_INPUT
    with_db(lambda db: audit(db, update.effective_user.id, "portfolio_admin_note", f"{uid}:{note['id']}"))
    db = load_db()
    await reply(update, "✅ یادداشت ثبت شد.\n\n" + _portfolio_user_text(db, uid), _portfolio_user_rows(db, uid))
    return ConversationHandler.END


async def portfolio_result_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_PORTFOLIO):
        return ConversationHandler.END
    query = update.callback_query
    _, uid, entry_id = str(query.data or "").split(":", 2)
    context.user_data["portfolio_result"] = (uid, int(entry_id))
    await query.answer()
    await edit(
        query,
        "📈 نتیجه را با قالب <code>درصد | قیمت خروج | مبلغ | یادداشت</code> وارد کنید. برای مقدار نامشخص <code>-</code> بفرستید.",
        [[InlineKeyboardButton("↩️ انصراف", callback_data=f"portfolio_user:{uid}")]],
    )
    return PORTFOLIO_RESULT_INPUT


async def portfolio_result_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_PORTFOLIO):
        return ConversationHandler.END
    target = context.user_data.get("portfolio_result")
    parts = [part.strip() for part in (update.effective_message.text or "").split("|", 3)]
    if not target or len(parts) != 4:
        await reply(update, "❌ قالب نامعتبر است.")
        return PORTFOLIO_RESULT_INPUT
    uid, entry_id = target
    try:
        pnl = float(parts[0].replace(",", ""))
        exit_price = None if parts[1] in {"", "-"} else float(parts[1].replace(",", ""))
        amount = None if parts[2] in {"", "-"} else float(parts[2].replace(",", ""))
        row = with_db(lambda db: update_journal_result(db, uid, entry_id, pnl_percent=pnl, exit_price=exit_price, pnl_amount=amount, note=parts[3]))
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return PORTFOLIO_RESULT_INPUT
    context.user_data.pop("portfolio_result", None)
    with_db(lambda db: audit(db, update.effective_user.id, "portfolio_result_update", f"{uid}:{entry_id}:{row['pnl_percent']}"))
    db = load_db()
    await reply(update, "✅ نتیجه ژورنال بروزرسانی شد.\n\n" + _portfolio_user_text(db, uid), _portfolio_user_rows(db, uid))
    return ConversationHandler.END


def _admin_user_profile_text(db: dict[str, Any], uid: str, user: dict[str, Any]) -> str:
    profile = build_user_profile(db, uid)
    points = int(profile.get("points_current", 0))
    vip = db.get("vip_users", {}).get(uid)
    vip_active = is_vip(db, uid)
    ban = active_ban(db, uid)
    vip_suffix = f" تا {display_dt(vip.get('expires_at'))}" if vip_active and vip else ""
    return (
        "👤 <b>پروفایل کامل کاربر</b>\n\n"
        f"🆔 <code>{uid}</code>\n"
        f"نام: {esc(user.get('first_name') or '-')} {esc(user.get('last_name') or '')}\n"
        f"نام کاربری: @{esc(user.get('username') or '-')}\n"
        f"🏷 دسته: <b>{esc(profile.get('primary_category_label') or 'کاربر عادی')}</b>\n"
        f"⭐ مانده: <b>{points:,}</b> | دریافتی: <b>{int(profile.get('points_received', 0)):,}</b>"
        f" | خرج‌شده: <b>{int(profile.get('points_spent', 0)):,}</b>\n"
        f"💎 VIP: <b>{'فعال' if vip_active else 'غیرفعال'}</b>{vip_suffix}\n"
        f"🧾 خرید اشتراک: <b>{int(profile.get('vip_purchase_count', 0))}</b>"
        f" | تمدید: <b>{int(profile.get('vip_renewal_count', 0))}</b>"
        f" | هزینه: <b>{int(profile.get('vip_spend', 0)):,}</b> تومان\n"
        f"🎓 خرید آموزش: <b>{int(profile.get('education_purchase_count', 0))}</b>\n"
        f"🎫 تیکت‌ها: <b>{int(profile.get('ticket_count', 0))}</b>\n"
        f"🎁 جوایز: <b>{int(profile.get('reward_count', 0))}</b>\n"
        f"📊 کل فعالیت: <b>{int(profile.get('activity_summary', {}).get('total', 0)):,}</b>\n"
        f"🚫 وضعیت مسدودی: <b>{'مسدود' if ban else 'آزاد'}</b>\n"
        f"آخرین فعالیت: {display_dt(profile.get('activity_summary', {}).get('last_at') or user.get('last_seen_at'))}"
    )


async def admin_user_search(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    mode = str(context.user_data.get("admin_user_search_mode") or "users")
    permission = PERMISSION_CRM if mode == "crm" else PERMISSION_USERS
    if not await require_admin(update, permission):
        return ConversationHandler.END
    try:
        uid, user = find_registered_user(load_db(), update.effective_message.text or "")
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return ADMIN_USER_SEARCH
    context.user_data["admin_user_uid"] = uid
    db = load_db()
    if mode == "crm":
        summary = with_db(lambda database: crm_summary(database, uid))
        profile = summary["profile"]
        tags = "، ".join(profile.get("tags", [])) or "بدون برچسب"
        notes = profile.get("notes", [])
        last_notes = "\n".join(
            f"• {esc(item.get('text'))} — ادمین <code>{esc(item.get('admin_id'))}</code>"
            for item in notes[-3:]
            if isinstance(item, dict)
        ) or "یادداشتی ثبت نشده است."
        text = (
            _admin_user_profile_text(db, uid, user)
            + "\n\n🗂 <b>اطلاعات CRM</b>\n"
            + f"🏷 برچسب‌ها: {esc(tags)}\n"
            + f"📌 وضعیت: <b>{esc(profile.get('status', 'normal'))}</b>\n"
            + f"🧩 گروه اصلی: <b>{esc(summary.get('primary_category_label') or 'دسته‌بندی‌نشده')}</b>\n"
            + f"🏷 گروه‌های خودکار: {esc('، '.join(summary.get('segment_labels', [])) or 'ندارد')}\n"
            + f"👮 ادمین مسئول: <code>{esc(profile.get('assigned_admin') or '-')}</code>\n"
            + f"⏰ پیگیری بعدی: {display_dt(profile.get('follow_up_at')) if profile.get('follow_up_at') else '-'}\n"
            + f"💰 خرید VIP تأییدشده: <b>{summary['vip_approved']}</b> | {summary['vip_spend']:,} تومان\n"
            + f"🎓 خرید آموزش: <b>{summary['education_orders']}</b> | {summary['education_spend']:,} تومان\n"
            + f"🎫 تیکت‌ها: <b>{summary['tickets']}</b> (باز: {summary['open_tickets']})\n"
            + f"👥 معرفی موفق: <b>{summary['referrals']}</b>\n"
            + f"🎁 جوایز: <b>{summary['rewards']}</b>\n\n"
            + f"📝 <b>آخرین یادداشت‌ها</b>\n{last_notes}"
        )
        rows = [
            [
                InlineKeyboardButton("📝 افزودن یادداشت", callback_data="crm_note"),
                InlineKeyboardButton("🏷 افزودن/حذف برچسب", callback_data="crm_tag"),
            ],
            [
                InlineKeyboardButton("⏰ تعیین پیگیری", callback_data="crm_followup"),
                InlineKeyboardButton("✅ بستن پیگیری", callback_data="crm_followup_clear"),
            ],
            [
                InlineKeyboardButton("📦 سفارش‌های VIP", callback_data=f"crm_orders:{uid}"),
                InlineKeyboardButton("🎓 خریدهای آموزش", callback_data=f"crm_edu:{uid}"),
            ],
            [InlineKeyboardButton("🧩 تقسیم مشتریان", callback_data="a_crm_segments"), InlineKeyboardButton("🔎 پرونده کاربر دیگر", callback_data="a_crm")],
            [InlineKeyboardButton("↩️ کاربران و CRM", callback_data="admin_cat:users")],
        ]
        await reply(update, text, rows)
        return ConversationHandler.END
    rows = [
        [InlineKeyboardButton("➕ افزایش امتیاز", callback_data="admin_user_points:add"), InlineKeyboardButton("➖ کاهش امتیاز", callback_data="admin_user_points:sub")],
        [InlineKeyboardButton("🚫 مسدودی ۷ روزه", callback_data="admin_user_ban:7"), InlineKeyboardButton("⛔ مسدودی دائم", callback_data="admin_user_ban:perm")],
        [InlineKeyboardButton("✅ رفع مسدودی", callback_data="admin_user_unban"), InlineKeyboardButton("🎁 مشاهده جوایز", callback_data=f"a_user_rewards:{uid}")],
        [InlineKeyboardButton("🗂 مشاهده CRM کامل", callback_data=f"crm_open:{uid}")],
        [InlineKeyboardButton("➕ افزودن به کانال خصوصی", callback_data="admin_private_add")],
        [InlineKeyboardButton("➖ حذف از کانال خصوصی", callback_data="admin_private_remove")],
        [InlineKeyboardButton("🔎 جستجوی کاربر دیگر", callback_data="a_users"), InlineKeyboardButton("🔙 پنل", callback_data="admin_home")],
    ]
    await reply(update, _admin_user_profile_text(db, uid, user), rows)
    return ConversationHandler.END


async def admin_user_points_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_USERS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    uid = context.user_data.get("admin_user_uid")
    if not uid:
        await query.answer("ابتدا کاربر را جستجو کنید", show_alert=True)
        return ConversationHandler.END
    context.user_data["admin_points_mode"] = query.data.split(":", 1)[1]
    await edit(query, "مقدار و دلیل را به شکل زیر بفرستید:\n<code>50 | جایزه فعالیت</code>", back("a_users"))
    return ADMIN_USER_POINTS


async def admin_user_points_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_USERS):
        return ConversationHandler.END
    try:
        amount_text, reason = [part.strip() for part in (update.effective_message.text or "").split("|", 1)]
        amount = int(amount_text.replace(",", ""))
        if amount <= 0 or amount > 1_000_000:
            raise ValueError("مقدار باید بین ۱ تا ۱٬۰۰۰٬۰۰۰ باشد")
        uid = str(context.user_data["admin_user_uid"])
        mode = context.user_data.get("admin_points_mode")
        signed = amount if mode == "add" else -amount
        total = with_db(lambda db: add_points(db, uid, signed, f"admin:{update.effective_user.id}:{reason}"))
        with_db(lambda db: audit(db, update.effective_user.id, "user_points_change", f"{uid}:{signed}:{reason}"))
    except (ValueError, KeyError) as exc:
        await reply(update, f"❌ {esc(exc)}")
        return ADMIN_USER_POINTS
    await reply(update, f"✅ امتیاز کاربر <code>{uid}</code> تغییر کرد. موجودی جدید: <b>{total}</b>", back("admin_home"))
    return ConversationHandler.END


async def admin_user_ban_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_USERS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    uid = context.user_data.get("admin_user_uid")
    if not uid:
        await query.answer("ابتدا کاربر را جستجو کنید", show_alert=True)
        return ConversationHandler.END
    value = query.data.split(":", 1)[1]
    context.user_data["admin_ban_days"] = None if value == "perm" else int(value)
    await edit(query, "دلیل مسدودی را بنویسید:", back("a_users"))
    return ADMIN_USER_BAN_REASON


async def admin_user_ban_reason(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_USERS):
        return ConversationHandler.END
    uid = str(context.user_data.get("admin_user_uid") or "")
    reason = (update.effective_message.text or "").strip()
    try:
        row = with_db(lambda db: set_user_ban(db, uid, days=context.user_data.get("admin_ban_days"), reason=reason, admin_id=update.effective_user.id))
        with_db(lambda db: audit(db, update.effective_user.id, "user_ban", f"{uid}:{row.get('expires_at') or 'permanent'}"))
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return ADMIN_USER_BAN_REASON
    await reply(update, f"✅ کاربر <code>{uid}</code> مسدود شد.", back("admin_home"))
    return ConversationHandler.END


async def admin_user_unban(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_USERS):
        return
    query = update.callback_query
    await query.answer()
    uid = context.user_data.get("admin_user_uid")
    if not uid:
        await query.answer("ابتدا کاربر را جستجو کنید", show_alert=True)
        return
    ok = with_db(lambda db: unban_user(db, uid))
    with_db(lambda db: audit(db, query.from_user.id, "user_unban", str(uid)))
    await query.answer("رفع مسدودی انجام شد" if ok else "کاربر مسدود نبود", show_alert=True)
    await edit(query, "✅ عملیات انجام شد.", back("admin_home"))


async def admin_private_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_USERS):
        return ConversationHandler.END
    query = update.callback_query
    uid = context.user_data.get("admin_user_uid")
    if not uid:
        await query.answer("ابتدا کاربر را جستجو کنید", show_alert=True)
        return ConversationHandler.END
    await query.answer()
    await edit(
        query,
        "مدت دسترسی کاربر به کانال خصوصی را به روز وارد کنید:\n"
        "مثال: <code>30</code>\n\n"
        "حداقل ۱ روز و حداکثر ۳۶۵۰ روز.",
        back("a_users"),
    )
    return ADMIN_PRIVATE_CHANNEL_DAYS


async def admin_private_add_days(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_USERS):
        return ConversationHandler.END
    uid = str(context.user_data.get("admin_user_uid") or "")
    try:
        days = parse_positive_int(update.effective_message.text or "")
        if days > 3650:
            raise ValueError("مدت دسترسی نمی‌تواند بیشتر از ۳۶۵۰ روز باشد")
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return ADMIN_PRIVATE_CHANNEL_DAYS

    snapshot = load_db()
    if uid not in snapshot.get("users", {}) and uid not in snapshot.get("vip_users", {}):
        await reply(update, "❌ کاربر در دیتابیس پیدا نشد.", back("a_users"))
        return ConversationHandler.END

    expiry = projected_vip_expiry(snapshot, uid, days)
    invite_link: str | None = None
    try:
        invite_link = await restore_vip_channel_access(context.bot, int(uid), utc_iso(expiry))
    except TelegramError:
        logger.exception("Could not prepare private-channel access for %s", uid)
        await reply(
            update,
            "❌ ساخت لینک یک‌بارمصرف یا آماده‌سازی دسترسی کانال ناموفق بود. دسترسی ادمین ربات در کانال را بررسی کنید.",
            back("a_users"),
        )
        return ConversationHandler.END

    def commit_access(db: dict[str, Any]) -> dict[str, Any] | None:
        if uid not in db.get("users", {}) and uid not in db.get("vip_users", {}):
            return None
        record = activate_vip(db, uid, days, invite_link=invite_link, fixed_expires_at=expiry)
        audit(db, update.effective_user.id, "private_channel_add", f"{uid}/{days}d")
        return record

    try:
        record = with_db(commit_access)
    except Exception:
        logger.exception("Could not commit private-channel access for %s", uid)
        record = None

    if not record:
        try:
            if invite_link:
                await context.bot.revoke_chat_invite_link(
                    chat_id=SETTINGS.private_channel_id,
                    invite_link=invite_link,
                )
        except TelegramError:
            logger.warning("Could not revoke unused private-channel invite for %s", uid)
        await reply(update, "❌ ثبت نهایی دسترسی انجام نشد.", back("a_users"))
        return ConversationHandler.END

    notification_sent = True
    try:
        await _telegram_request_with_button_fallback(context.bot.send_message, 
            int(uid),
            "✅ دسترسی شما به کانال خصوصی فعال شد.\n"
            f"⏳ پایان دسترسی: {display_dt(record['expires_at'])}\n"
            "🔗 لینک یک‌بارمصرف ورود:\n"
            f"{invite_link}",
        )
    except TelegramError:
        notification_sent = False
        logger.info("Could not send private-channel invite to %s", uid)

    delivery_note = "لینک برای کاربر ارسال شد." if notification_sent else "ارسال پیام به کاربر ناموفق بود؛ لینک را دستی برای او بفرستید."
    await reply(
        update,
        f"✅ دسترسی کاربر <code>{uid}</code> تا {display_dt(record['expires_at'])} فعال شد.\n"
        f"{delivery_note}\n\n🔗 <code>{esc(invite_link)}</code>",
        back("a_users"),
    )
    return ConversationHandler.END


async def admin_private_remove(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_USERS):
        return
    query = update.callback_query
    uid = str(context.user_data.get("admin_user_uid") or "")
    if not uid:
        await query.answer("ابتدا کاربر را جستجو کنید", show_alert=True)
        return
    await query.answer()

    current = load_db().get("vip_users", {}).get(uid, {})
    invite_link = str(current.get("invite_link") or "")
    if invite_link:
        try:
            await context.bot.revoke_chat_invite_link(
                chat_id=SETTINGS.private_channel_id,
                invite_link=invite_link,
            )
        except TelegramError:
            logger.info("Stored invite for %s was already invalid or could not be revoked", uid)

    def queue_removal(db: dict[str, Any]) -> None:
        record = db.setdefault("vip_users", {}).setdefault(uid, {})
        record.update(
            {
                "status": "expired",
                "expires_at": utc_iso(),
                "invite_link": None,
                "updated_at": utc_iso(),
                "channel_removed_at": None,
                "channel_removal_status": "pending",
                "channel_removal_phase": "ban",
                "channel_removal_attempts": 0,
                "channel_removal_next_retry_at": None,
                "channel_removal_last_error": None,
            }
        )
        audit(db, query.from_user.id, "private_channel_remove", uid)

    with_db(queue_removal)
    await check_expired_vips(context)
    result = load_db().get("vip_users", {}).get(uid, {})
    if result.get("channel_removed_at"):
        await edit(query, f"✅ کاربر <code>{uid}</code> از کانال خصوصی حذف شد.", back("a_users"))
    else:
        await edit(
            query,
            f"⚠️ حذف کاربر <code>{uid}</code> ثبت شد، اما تلگرام فعلاً عملیات را کامل نکرد. ربات به‌صورت خودکار دوباره تلاش می‌کند.",
            back("a_users"),
        )


def _broadcast_body_and_options(raw: str) -> tuple[str, str | None, list[dict[str, str]]]:
    lines = str(raw or "").splitlines()
    scheduled_for: str | None = None
    buttons: list[dict[str, str]] = []
    if lines:
        matched = re.fullmatch(r"\s*@(?:schedule|زمان)\s+(.+?)\s*", lines[0], flags=re.IGNORECASE)
        if matched:
            scheduled_for = parse_schedule_time(matched.group(1), timezone=SETTINGS.timezone).isoformat()
            lines = lines[1:]
    body_lines: list[str] = []
    for line in lines:
        matched = re.fullmatch(r"\s*\[\[(.{1,64})\|((?:https?://|tg://).+?)\]\]\s*", line)
        if matched:
            buttons.append({"label": matched.group(1).strip(), "url": matched.group(2).strip()})
        else:
            body_lines.append(line)
    return "\n".join(body_lines).strip(), scheduled_for, buttons[:8]


def _broadcast_payloads_from_message(message: Any) -> tuple[list[dict[str, Any]], str | None]:
    raw = str(message.text or message.caption or "")
    body, scheduled_for, buttons = _broadcast_body_and_options(raw)
    if message.photo:
        return [{"type": "photo", "file_id": message.photo[-1].file_id, "caption": body, "buttons": buttons}], scheduled_for
    if message.video:
        return [{"type": "video", "file_id": message.video.file_id, "caption": body, "buttons": buttons}], scheduled_for
    if message.document:
        return [{"type": "document", "file_id": message.document.file_id, "caption": body, "buttons": buttons}], scheduled_for
    if message.audio:
        return [{"type": "audio", "file_id": message.audio.file_id, "caption": body, "buttons": buttons}], scheduled_for
    if message.voice:
        return [{"type": "voice", "file_id": message.voice.file_id, "caption": body, "buttons": buttons}], scheduled_for
    if not body:
        raise ValueError("متن یا رسانه‌ای برای ارسال پیدا نشد")
    variants = [part.strip() for part in re.split(r"\n\s*---AB---\s*\n", body, maxsplit=1)]
    return [{"type": "text", "text": part, "buttons": buttons} for part in variants if part], scheduled_for


def _broadcast_markup(content: dict[str, Any]) -> InlineKeyboardMarkup | None:
    buttons = content.get("buttons", [])
    rows = [
        [InlineKeyboardButton(str(item.get("label") or "لینک"), url=str(item.get("url") or ""))]
        for item in buttons
        if isinstance(item, dict) and str(item.get("url") or "").startswith(("https://", "http://", "tg://"))
    ]
    return InlineKeyboardMarkup(rows) if rows else None


async def _send_broadcast_content(bot: Any, user_id: int, content: dict[str, Any]) -> None:
    kind = str(content.get("type") or "text")
    markup = _broadcast_markup(content)
    common = {"reply_markup": markup} if markup else {}
    if kind == "text":
        await _telegram_request_with_button_fallback(bot.send_message, user_id, str(content.get("text") or ""), **common)
        return
    method = {
        "photo": bot.send_photo,
        "video": bot.send_video,
        "document": bot.send_document,
        "audio": bot.send_audio,
        "voice": bot.send_voice,
    }.get(kind)
    if method is None:
        raise ValueError("نوع پیام همگانی ناشناخته است")
    kwargs = {kind: str(content.get("file_id") or ""), "caption": str(content.get("caption") or ""), **common}
    await _telegram_request_with_button_fallback(method, user_id, **kwargs)


async def a_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_BROADCAST):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    rows = [
        [InlineKeyboardButton("📊 صف و وضعیت ارسال‌ها", callback_data="broadcast_queue_panel")],
        [InlineKeyboardButton("همه کاربران", callback_data="bcast_segment:all")],
        [InlineKeyboardButton("کاربران عادی", callback_data="bcast_segment:normal"), InlineKeyboardButton("VIPها", callback_data="bcast_segment:vip")],
        [InlineKeyboardButton("غیرفعال‌های ۳۰ روزه", callback_data="bcast_segment:inactive"), InlineKeyboardButton("برندگان", callback_data="bcast_segment:winners")],
        back("admin_home")[0],
    ]
    await edit(query, "📣 گروه دریافت‌کننده را انتخاب کنید:", rows)
    return BROADCAST_SEGMENT


async def broadcast_segment(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_BROADCAST):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    segment = query.data.split(":", 1)[1]
    context.user_data["broadcast_segment"] = segment
    count = len(user_segments(load_db(), segment))
    await edit(
        query,
        f"پیام متنی، عکس، ویدئو، فایل، صدا یا Voice را بفرستید. دریافت‌کنندگان: <b>{count}</b>\n\n"
        "زمان‌بندی اختیاری در خط اول: <code>@زمان 2026-06-28 09:30</code>\n"
        "دکمه URL در خط جدا: <code>[[عنوان|https://example.com]]</code>\n"
        "A/B متنی: دو نسخه را با خط <code>---AB---</code> جدا کنید.",
        back("admin_home"),
    )
    return BROADCAST_MESSAGE


async def broadcast_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_BROADCAST):
        return ConversationHandler.END
    segment = context.user_data.get("broadcast_segment", "all")
    recipients = user_segments(load_db(), segment)
    settings = control_module_state(load_db(), "broadcast")
    try:
        payloads, scheduled_for = _broadcast_payloads_from_message(update.effective_message)
        if any(payload.get("type") != "text" for payload in payloads) and not bool(settings.get("media", True)):
            raise ValueError("ارسال رسانه‌ای توسط مدیریت غیرفعال است")
        if any(payload.get("buttons") for payload in payloads) and not bool(settings.get("buttons", True)):
            raise ValueError("دکمه‌های پیام همگانی غیرفعال‌اند")
        if scheduled_for and not bool(settings.get("scheduled", True)):
            raise ValueError("زمان‌بندی ارسال همگانی غیرفعال است")
        if len(payloads) > 1 and not bool(settings.get("ab_test", True)):
            raise ValueError("A/B Test توسط مدیریت غیرفعال است")
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}", back("a_broadcast"))
        return BROADCAST_MESSAGE

    jobs: list[dict[str, Any]] = []
    if len(payloads) == 1:
        jobs.append(with_db(lambda db: enqueue_broadcast(
            db,
            admin_id=update.effective_user.id,
            segment=segment,
            recipients=recipients,
            content=payloads[0],
            scheduled_for=scheduled_for,
        )))
    else:
        groups = (recipients[::2], recipients[1::2])
        for index, payload in enumerate(payloads[:2]):
            jobs.append(with_db(lambda db, idx=index, item=payload: enqueue_broadcast(
                db,
                admin_id=update.effective_user.id,
                segment=f"{segment}:{'A' if idx == 0 else 'B'}",
                recipients=groups[idx],
                content=item,
                scheduled_for=scheduled_for,
                variant="A" if idx == 0 else "B",
            )))
    with_db(lambda db: audit(
        db,
        update.effective_user.id,
        "broadcast_queued",
        f"{','.join(str(job['id']) for job in jobs)}:{segment}:{len(recipients)}",
    ))
    ids = "، ".join(f"<code>{job['id']}</code>" for job in jobs)
    schedule_text = f"\\nزمان اجرا: <b>{display_dt(scheduled_for)}</b>" if scheduled_for else ""
    await reply(
        update,
        f"✅ ارسال وارد صف پایدار شد.\\nشناسه: {ids}\\nدریافت‌کننده: <b>{len(recipients)}</b>{schedule_text}\\n"
        "ارسال پس از Restart نیز ادامه پیدا می‌کند.",
        [[InlineKeyboardButton("📊 مشاهده وضعیت صف", callback_data="broadcast_queue_panel")], back("admin_home")[0]],
    )
    return ConversationHandler.END


async def broadcast_queue_panel(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    answer_callback: bool = True,
) -> None:
    if not await require_admin(update, PERMISSION_BROADCAST):
        return
    query = update.callback_query
    if answer_callback:
        await query.answer()
    jobs = [row for row in reversed(load_db().get("broadcast_queue", [])) if isinstance(row, dict)][:15]
    lines = ["📣 <b>صف پایدار ارسال همگانی</b>", ""]
    rows: list[list[InlineKeyboardButton]] = []
    for job in jobs:
        progress = broadcast_progress(job)
        lines.append(
            f"<code>{progress['id']}</code> | {esc(progress['status'])} | {esc((job.get('content') or {}).get('type') or 'text')} | "
            f"{progress['sent']}/{progress['total']} | خطا {progress['failed']} | {progress['percent']}٪"
            + (f" | زمان {display_dt(job.get('scheduled_for'))}" if job.get("scheduled_for") else "")
        )
        if progress["status"] not in {"completed", "cancelled"}:
            action = "resume" if progress["status"] == "paused" else "pause"
            action_label = "▶️ ادامه" if action == "resume" else "⏸ توقف"
            rows.append(
                [
                    InlineKeyboardButton(action_label, callback_data=f"broadcast_job_{action}:{job['id']}"),
                    InlineKeyboardButton("❌ لغو", callback_data=f"broadcast_job_cancel:{job['id']}"),
                ]
            )
    if not jobs:
        lines.append("هنوز ارسال صف‌شده‌ای وجود ندارد.")
    rows.append([InlineKeyboardButton("🔄 تازه‌سازی", callback_data="broadcast_queue_panel"), *back("a_broadcast")[0]])
    await edit(query, "\n".join(lines), rows)


async def broadcast_job_control(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_BROADCAST):
        return
    query = update.callback_query
    action, job_id = query.data.split(":", 1)
    if action.endswith("cancel"):
        changed = with_db(lambda db: cancel_broadcast(db, job_id))
    elif action.endswith("pause"):
        changed = with_db(lambda db: pause_broadcast(db, job_id))
    else:
        changed = with_db(lambda db: resume_broadcast(db, job_id))
    await query.answer("انجام شد" if changed else "وضعیت قابل تغییر نیست", show_alert=not changed)
    await broadcast_queue_panel(update, context, answer_callback=False)


async def broadcast_queue_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    settings = control_module_state(load_db(), "broadcast")
    batch_size = max(1, min(100, int(settings.get("batch_size", SETTINGS.broadcast_batch_size) or SETTINGS.broadcast_batch_size)))
    rate = max(1, min(30, int(settings.get("rate_per_second", 20) or 20)))
    batch = with_db(lambda db: claim_broadcast_batch(db, batch_size))
    if not batch:
        return
    results: list[dict[str, Any]] = []
    for item in batch["items"]:
        uid = str(item["user_id"])
        attempt = int(item.get("attempt", 1))
        try:
            await _send_broadcast_content(context.bot, int(uid), batch.get("content") or {"type": "text", "text": batch.get("message", "")})
            results.append({"user_id": uid, "attempt": attempt, "status": "sent"})
        except Forbidden as exc:
            results.append({"user_id": uid, "attempt": attempt, "status": "blocked", "error": str(exc)})
        except RetryAfter as exc:
            retry_after = getattr(exc, "retry_after", 1)
            seconds = retry_after.total_seconds() if hasattr(retry_after, "total_seconds") else float(retry_after)
            results.append({"user_id": uid, "attempt": attempt, "status": "retry", "error": f"retry_after:{seconds}"})
            await asyncio.sleep(min(5.0, max(0.1, seconds)))
        except TelegramError as exc:
            results.append({"user_id": uid, "attempt": attempt, "status": "retry", "error": exc.__class__.__name__})
        await asyncio.sleep(1 / rate)
    completed = with_db(
        lambda db: record_batch_results(db, batch["id"], batch["lease_token"], results)
    )
    if completed and completed.get("status") == "completed" and not completed.get("completion_notified"):
        progress = broadcast_progress(completed)
        try:
            await _telegram_request_with_button_fallback(
                context.bot.send_message,
                int(completed["admin_id"]),
                f"✅ ارسال <code>{completed['id']}</code> تمام شد.\n"
                f"موفق: <b>{progress['sent']}</b> | ناموفق: <b>{progress['failed']}</b> | مسدود: <b>{progress['blocked']}</b>",
                parse_mode=ParseMode.HTML,
            )
            with_db(lambda db: find_broadcast_job(db, completed["id"]).update({"completion_notified": True}))
        except TelegramError:
            logger.warning("Could not notify broadcast owner for %s", completed["id"])


async def a_export_csv(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_EXPORT_CSV):
        return
    query = update.callback_query
    await query.answer()
    await edit(
        query,
        "📦 <b>مرکز خروجی اطلاعات کاربران</b>\n\n"
        "خروجی کامل شامل دسته‌بندی کاربران، خرید و تمدید اشتراک، گردش امتیاز، فعالیت‌ها، جوایز، تیکت‌ها و فایل JSON کاربرمحور است.",
        [
            [InlineKeyboardButton("🗜 دانلود بسته کامل ZIP", callback_data="a_export_full")],
            [
                InlineKeyboardButton("👥 خلاصه کاربران CSV", callback_data="a_export_users"),
                InlineKeyboardButton("📋 فعالیت‌ها CSV", callback_data="a_export_activity"),
            ],
            [
                InlineKeyboardButton("⭐ دفتر امتیاز CSV", callback_data="a_export_points"),
                InlineKeyboardButton("💳 تراکنش‌ها CSV", callback_data="a_export_transactions"),
            ],
            back("admin_home")[0],
        ],
    )


async def _send_export_document(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    filename: str,
    content: bytes,
    caption: str,
    audit_action: str,
) -> None:
    if not await require_admin(update, PERMISSION_EXPORT_CSV):
        return
    query = update.callback_query
    await query.answer("در حال ساخت فایل…")
    document = io.BytesIO(content)
    document.name = filename
    await context.bot.send_document(query.from_user.id, document, caption=caption)
    with_db(lambda db: audit(db, query.from_user.id, audit_action, filename))


async def admin_export_full(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_EXPORT_CSV):
        return
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M")
    content = with_db(full_user_export_zip)
    await _send_export_document(
        update,
        context,
        filename=f"vordex-user-database-{stamp}.zip",
        content=content,
        caption="📦 خروجی کامل و دسته‌بندی‌شده اطلاعات کاربران",
        audit_action="export_user_database_zip",
    )


async def admin_export_users(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_EXPORT_CSV):
        return
    content = with_db(user_master_csv)
    await _send_export_document(
        update,
        context,
        filename="vordex-users-master.csv",
        content=content,
        caption="👥 خلاصه کامل کاربران و دسته‌بندی‌ها",
        audit_action="export_users_master_csv",
    )


async def admin_export_activity(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_EXPORT_CSV):
        return
    await _send_export_document(
        update,
        context,
        filename="vordex-user-activity.csv",
        content=user_activity_csv(load_db()),
        caption="📋 تاریخچه فعالیت‌های کاربران",
        audit_action="export_user_activity_csv",
    )


async def admin_export_points(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_EXPORT_CSV):
        return
    await _send_export_document(
        update,
        context,
        filename="vordex-points-ledger.csv",
        content=points_ledger_csv(load_db()),
        caption="⭐ دفتر کل امتیازهای دریافتی و خرج‌شده",
        audit_action="export_points_ledger_csv",
    )


async def admin_export_transactions(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_EXPORT_CSV):
        return
    await _send_export_document(
        update,
        context,
        filename="vordex-transactions.csv",
        content=transactions_csv(load_db()),
        caption="💳 خروجی تراکنش‌ها و جوایز",
        audit_action="export_transactions_csv",
    )


# ─────────────────────────────── Admin general ────────────────────────────────
def _delegated_admin_text(uid: str, row: dict[str, Any]) -> str:
    permissions = set(row.get("permissions", []))
    enabled = [PERMISSION_LABELS[item] for item in ALL_PERMISSIONS if item in permissions]
    enabled_lines = "\n".join(f"✅ {esc(label)}" for label in enabled) or "❌ هیچ دسترسی فعالی ندارد."
    return (
        "👮 <b>مدیریت دسترسی ادمین</b>\n\n"
        f"آیدی عددی: <code>{esc(uid)}</code>\n"
        f"دسترسی فعال: <b>{len(permissions)} از {len(ALL_PERMISSIONS)}</b>\n\n"
        f"{enabled_lines}\n\n"
        "با دکمه‌های زیر هر دسترسی را مستقل فعال یا غیرفعال کنید."
    )


def _delegated_admin_rows(uid: str, row: dict[str, Any]) -> list[list[InlineKeyboardButton]]:
    permissions = set(row.get("permissions", []))
    permission_buttons = [
        InlineKeyboardButton(
            f"{'✅' if permission in permissions else '❌'} {PERMISSION_SHORT_LABELS[permission]}",
            callback_data=f"admin_perm:{uid}:{permission}",
        )
        for permission in ALL_PERMISSIONS
    ]
    rows = [permission_buttons[index : index + 2] for index in range(0, len(permission_buttons), 2)]
    rows.extend(
        [
            [
                InlineKeyboardButton("✅ فعال‌سازی همه", callback_data=f"admin_perm_all:{uid}:on"),
                InlineKeyboardButton("🚫 لغو همه", callback_data=f"admin_perm_all:{uid}:off"),
            ],
            [InlineKeyboardButton("🗑 حذف کامل ادمین", callback_data=f"admin_remove:{uid}")],
            [InlineKeyboardButton("🔙 فهرست ادمین‌ها", callback_data="a_admins")],
        ]
    )
    return rows


def _delegated_admin_self_edit_error(actor_id: int | str, target_id: int | str) -> str | None:
    if is_admin(actor_id):
        return None
    try:
        if int(actor_id) == int(target_id):
            return "ادمین واگذارشده نمی‌تواند دسترسی‌های خودش را تغییر دهد."
    except (TypeError, ValueError):
        return "آیدی ادمین معتبر نیست."
    return None


async def a_admins(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_ADMIN_MANAGEMENT):
        return
    query = update.callback_query
    await query.answer()
    admins = delegated_admins(load_db())
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton("➕ افزودن ادمین با آیدی عددی", callback_data="admin_add")]
    ]
    for uid, row in sorted(admins.items(), key=lambda item: int(item[0])):
        count = len(set(row.get("permissions", [])))
        rows.append(
            [InlineKeyboardButton(f"👤 {uid} | {count}/{len(ALL_PERMISSIONS)} دسترسی", callback_data=f"admin_manage:{uid}")]
        )
    rows.append(back("admin_home")[0])
    text = (
        "👮 <b>مدیریت ادمین‌ها و دسترسی‌ها</b>\n\n"
        "ادمین‌های اصلی از متغیر <code>ADMIN_IDS</code> خوانده می‌شوند و از این قسمت حذف نمی‌شوند.\n"
        "برای هر ادمین می‌توانید تمام بخش‌های پنل را جداگانه فعال یا غیرفعال کنید. "
        "مجوز «مدیریت ادمین‌ها» به فرد اجازه می‌دهد برای سایر افراد ادمین بسازد و دسترسی تعیین کند."
    )
    if not admins:
        text += "\n\nهنوز ادمین واگذارشده‌ای ثبت نشده است."
    await edit(query, text, rows)


async def admin_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_ADMIN_MANAGEMENT):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    await edit(
        query,
        "آیدی عددی تلگرام فرد را وارد کنید.\n\nنمونه: <code>123456789</code>\nفرد می‌تواند با دستور <code>/id</code> آیدی خود را ببیند.",
        back("a_admins"),
    )
    return ADMIN_ADD_ID


async def admin_add_id_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_ADMIN_MANAGEMENT):
        return ConversationHandler.END
    raw = _ascii_digits(update.effective_message.text or "").strip()
    if not raw.isdigit():
        await reply(update, "❌ آیدی باید فقط شامل عدد باشد. دوباره وارد کنید:", back("a_admins"))
        return ADMIN_ADD_ID
    try:
        uid = normalize_admin_id(raw)
        error = _delegated_admin_self_edit_error(update.effective_user.id, uid)
        if error:
            raise ValueError(error)
        row = with_db(lambda db: upsert_delegated_admin(db, uid, [], update.effective_user.id))
        with_db(lambda db: audit(db, update.effective_user.id, "delegated_admin_add", uid))
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}", back("a_admins"))
        return ADMIN_ADD_ID
    await reply(
        update,
        _delegated_admin_text(uid, row) + "\n\nاکنون دسترسی‌های موردنظر را فعال کنید.",
        _delegated_admin_rows(uid, row),
    )
    return ConversationHandler.END


async def admin_manage(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_ADMIN_MANAGEMENT):
        return
    query = update.callback_query
    await query.answer()
    uid = query.data.split(":", 1)[1]
    error = _delegated_admin_self_edit_error(query.from_user.id, uid)
    if error:
        await query.answer(error, show_alert=True)
        return
    row = get_delegated_admin(load_db(), uid)
    if not row:
        await edit(query, "❌ این ادمین پیدا نشد.", back("a_admins"))
        return
    await edit(query, _delegated_admin_text(uid, row), _delegated_admin_rows(uid, row))


async def admin_permission_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_ADMIN_MANAGEMENT):
        return
    query = update.callback_query
    await query.answer()
    _, uid, permission = query.data.split(":", 2)
    error = _delegated_admin_self_edit_error(query.from_user.id, uid)
    if error:
        await query.answer(error, show_alert=True)
        return
    try:
        row = with_db(lambda db: toggle_permission(db, uid, permission, query.from_user.id))
        with_db(lambda db: audit(db, query.from_user.id, "delegated_admin_permission", f"{uid}:{permission}"))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await edit(query, _delegated_admin_text(uid, row), _delegated_admin_rows(uid, row))


async def admin_permissions_all(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_ADMIN_MANAGEMENT):
        return
    query = update.callback_query
    await query.answer()
    _, uid, mode = query.data.split(":", 2)
    error = _delegated_admin_self_edit_error(query.from_user.id, uid)
    if error:
        await query.answer(error, show_alert=True)
        return
    if operation_requires_approval(load_db(), "admin_all_permissions"):
        row = with_db(
            lambda db: create_pending_approval(
                db,
                "admin_all_permissions",
                {"uid": uid, "mode": mode},
                query.from_user.id,
                description=f"{'اعطای همه دسترسی‌ها به' if mode == 'on' else 'لغو همه دسترسی‌های'} ادمین {uid}",
            )
        )
        await _notify_pending_approval(context, row)
        await edit(query, "🔐 تغییر همه مجوزها برای تأیید ادمین دوم ارسال شد.", back("a_admins"))
        return
    permissions = ALL_PERMISSIONS if mode == "on" else ()
    try:
        row = with_db(lambda db: set_permissions(db, uid, permissions, query.from_user.id))
        with_db(lambda db: audit(db, query.from_user.id, "delegated_admin_permissions_all", f"{uid}:{mode}"))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await edit(query, _delegated_admin_text(uid, row), _delegated_admin_rows(uid, row))


async def admin_remove(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_ADMIN_MANAGEMENT):
        return
    query = update.callback_query
    await query.answer()
    uid = query.data.split(":", 1)[1]
    error = _delegated_admin_self_edit_error(query.from_user.id, uid)
    if error:
        await query.answer(error, show_alert=True)
        return
    if operation_requires_approval(load_db(), "admin_remove"):
        row = with_db(
            lambda db: create_pending_approval(
                db,
                "admin_remove",
                {"uid": uid},
                query.from_user.id,
                description=f"حذف کامل دسترسی ادمین {uid}",
            )
        )
        await _notify_pending_approval(context, row)
        await edit(query, "🔐 حذف ادمین برای تأیید ادمین دوم ارسال شد.", back("a_admins"))
        return
    try:
        removed = with_db(lambda db: remove_delegated_admin(db, uid))
        if removed:
            with_db(lambda db: audit(db, query.from_user.id, "delegated_admin_remove", uid))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await edit(query, "✅ دسترسی ادمین به‌طور کامل حذف شد." if removed else "❌ ادمین پیدا نشد.", back("a_admins"))


async def admin_home(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, allow_limited=True):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    await edit(query, admin_home_text(query.from_user.id), admin_menu(query.from_user.id))
    return ConversationHandler.END


async def admin_navigation(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, allow_limited=True):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    category = str(query.data or "").split(":", 1)[1] if ":" in str(query.data or "") else ""
    granted = _admin_granted_permissions(query.from_user.id)
    if not _admin_category_available(category, granted):
        await query.answer("به این مرکز دسترسی ندارید.", show_alert=True)
        return ConversationHandler.END
    await edit(
        query,
        admin_category_text(category),
        admin_category_menu(category, query.from_user.id),
    )
    return ConversationHandler.END


async def a_pending(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_PAYMENTS):
        return
    query = update.callback_query
    await query.answer()
    try:
        page = int(query.data.split(":", 1)[1]) if ":" in query.data else 0
    except (TypeError, ValueError):
        page = 0
    page = max(0, page)
    rows_all = [
        item
        for item in reversed(load_db().get("vip_orders", []))
        if isinstance(item, dict) and item.get("status") in {"pending", "approving"}
    ]
    page_size = 10
    max_page = max(0, (len(rows_all) - 1) // page_size)
    page = min(page, max_page)
    pending = rows_all[page * page_size : (page + 1) * page_size]
    if not pending:
        await edit(query, "📥 سفارش معلقی وجود ندارد.", back("admin_home"))
        return
    rows: list[list[InlineKeyboardButton]] = []
    for order in pending:
        state = "🔄" if order.get("status") == "approving" else "📄"
        rows.append(
            [
                InlineKeyboardButton(
                    f"{state} {order.get('order_id')} | {int(order.get('price', 0) or 0):,}",
                    callback_data=f"pending_detail:{order.get('order_id')}:{page}",
                )
            ]
        )
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton("◀️ قبلی", callback_data=f"a_pending:{page - 1}"))
    if page < max_page:
        nav.append(InlineKeyboardButton("بعدی ▶️", callback_data=f"a_pending:{page + 1}"))
    if nav:
        rows.append(nav)
    rows += back("admin_home")
    await edit(
        query,
        f"📥 <b>پرداخت‌های در حال بررسی</b>\nتعداد کل: {len(rows_all)}\nصفحه {page + 1} از {max_page + 1}",
        rows,
    )


async def pending_detail(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_PAYMENTS):
        return
    query = update.callback_query
    await query.answer()
    parts = query.data.split(":")
    order_id = parts[1] if len(parts) > 1 else ""
    try:
        page = int(parts[2]) if len(parts) > 2 else 0
    except ValueError:
        page = 0
    order = find_vip_order(load_db(), order_id)
    if not order:
        await query.answer("سفارش پیدا نشد.", show_alert=True)
        return
    caption = _order_caption(order)
    markup = _order_keyboard(order, page=page)
    try:
        if order.get("receipt_file_id"):
            await _telegram_request_with_button_fallback(context.bot.send_photo, 
                chat_id=query.message.chat.id,
                photo=order["receipt_file_id"],
                caption=caption,
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
        else:
            await _telegram_request_with_button_fallback(context.bot.send_message, 
                chat_id=query.message.chat.id,
                text=caption + "\n\nℹ️ این سفارش کوپن ۱۰۰٪ دارد و فیش ندارد.",
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
    except TelegramError:
        logger.exception("Could not display pending order %s", order_id)
        await query.answer("نمایش جزئیات ناموفق بود؛ لاگ سرور را بررسی کنید.", show_alert=True)



def _dashboard_rows(user_id: int | str, current_page: str) -> list[list[InlineKeyboardButton]]:
    labels = [
        ("overview", "📊 خلاصه"),
        ("sales", "💰 فروش"),
        ("users", "👥 کاربران"),
        ("support", "🎫 پشتیبانی"),
        ("signals", "📡 سیگنال"),
        ("system", "⚙️ سیستم"),
    ]
    buttons = [
        InlineKeyboardButton(("✅ " if page == current_page else "") + label, callback_data=f"a_dash:{page}")
        for page, label in labels
    ]
    rows = [buttons[index : index + 2] for index in range(0, len(buttons), 2)]
    actions: list[InlineKeyboardButton] = []
    if _has_admin_permission(user_id, PERMISSION_PAYMENTS):
        actions.append(InlineKeyboardButton("📥 پرداخت‌های معلق", callback_data="a_pending"))
    if _has_admin_permission(user_id, PERMISSION_TICKETS):
        actions.append(InlineKeyboardButton("🎫 تیکت‌های باز", callback_data="a_tickets"))
    if actions:
        rows.append(actions[:2])
    actions = []
    if _has_admin_permission(user_id, PERMISSION_PAID_EDUCATION):
        actions.append(InlineKeyboardButton("🎓 پرداخت آموزش", callback_data="a_edu_orders"))
    if _has_admin_permission(user_id, PERMISSION_CRM):
        actions.append(InlineKeyboardButton("🗂 CRM", callback_data="a_crm"))
    if actions:
        rows.append(actions[:2])
    if _has_admin_permission(user_id, PERMISSION_DASHBOARD):
        rows.append([InlineKeyboardButton("📈 مشاهده قیف فروش", callback_data="a_sales_funnel")])
    rows.append(
        [
            InlineKeyboardButton("🔄 تازه‌سازی", callback_data=f"a_dash:{current_page}"),
            InlineKeyboardButton("🔙 پنل مدیریت", callback_data="admin_home"),
        ]
    )
    return rows


def _dashboard_text(snapshot: dict[str, Any], page: str) -> str:
    users = snapshot["users"]
    vip = snapshot["vip"]
    sales = snapshot["sales"]
    support = snapshot["support"]
    signals = snapshot["signals"]
    engagement = snapshot["engagement"]
    system = snapshot["system"]

    if page == "sales":
        return (
            "💰 <b>داشبورد فروش و درآمد</b>\n\n"
            "<b>درآمد کل VIP + آموزش</b>\n"
            f"امروز: <b>{sales['total']['today']:,} تومان</b> ({sales['total']['today_count']} پرداخت)\n"
            f"۷ روز: <b>{sales['total']['days_7']:,} تومان</b> ({sales['total']['days_7_count']} پرداخت)\n"
            f"۳۰ روز: <b>{sales['total']['days_30']:,} تومان</b> ({sales['total']['days_30_count']} پرداخت)\n"
            f"کل دوره: <b>{sales['total']['all']:,} تومان</b> ({sales['total']['all_count']} پرداخت)\n\n"
            "<b>تفکیک درآمد</b>\n"
            f"💎 VIP در ۳۰ روز: <b>{sales['vip']['days_30']:,} تومان</b>\n"
            f"🎓 آموزش در ۳۰ روز: <b>{sales['education']['days_30']:,} تومان</b>\n"
            f"📥 سفارش VIP معلق: <b>{vip['pending_orders']}</b>\n"
            f"🎓 پرداخت آموزش معلق: <b>{sales['pending_education']}</b>\n\n"
            "<b>شاخص‌های فروش</b>\n"
            f"نرخ تبدیل به خریدار VIP: <b>{users['conversion_rate']:.1f}٪</b>\n"
            f"نرخ خریدار تکراری: <b>{users['renewal_rate']:.1f}٪</b>\n"
            f"خریداران VIP یکتا: <b>{users['unique_vip_buyers']}</b>\n"
            f"خریداران تکراری: <b>{users['repeat_vip_buyers']}</b>"
        )

    if page == "users":
        total = max(1, int(users["total"]))
        segments = users.get("segments", {})
        return (
            "👥 <b>داشبورد کاربران</b>\n\n"
            f"کل کاربران: <b>{users['total']:,}</b>\n"
            f"کاربر جدید امروز: <b>{users['new_today']}</b>\n"
            f"کاربر جدید ۷ روز: <b>{users['new_7d']}</b>\n"
            f"کاربر جدید ۳۰ روز: <b>{users['new_30d']}</b>\n\n"
            "<b>فعالیت کاربران</b>\n"
            f"فعال در ۲۴ ساعت: <b>{users['active_24h']}</b> ({users['active_24h'] / total * 100:.1f}٪)\n"
            f"فعال در ۷ روز: <b>{users['active_7d']}</b> ({users['active_7d'] / total * 100:.1f}٪)\n"
            f"فعال در ۳۰ روز: <b>{users['active_30d']}</b> ({users['active_30d'] / total * 100:.1f}٪)\n\n"
            "<b>اشتراک و وضعیت</b>\n"
            f"VIP فعال: <b>{vip['active']}</b>\n"
            f"منقضی‌شونده تا ۷ روز: <b>{vip['expiring_7d']}</b>\n"
            f"VIP منقضی: <b>{vip['expired']}</b>\n"
            f"کاربران مسدود: <b>{users['banned']}</b>\n\n"
            "<b>دسته‌بندی مشتریان</b>\n"
            f"خریدار بار اول: <b>{int(segments.get('first_buyer', 0))}</b>\n"
            f"خریدار تکراری: <b>{int(segments.get('repeat_buyer', 0))}</b>\n"
            f"مشتری وفادار: <b>{int(segments.get('loyal_buyer', 0))}</b>\n"
            f"مشتری باارزش: <b>{int(segments.get('high_value', 0))}</b>\n"
            f"خرج‌کننده امتیاز: <b>{int(segments.get('points_spender', 0))}</b>\n"
            f"کاربر غیرفعال: <b>{int(segments.get('inactive_user', 0))}</b>"
        )

    if page == "support":
        return (
            "🎫 <b>داشبورد پشتیبانی و تعامل</b>\n\n"
            f"تیکت باز: <b>{support['open']}</b>\n"
            f"تیکت بدون رسیدگی بیش از ۲۴ ساعت: <b>{support['stale_24h']}</b>\n"
            f"تیکت بسته‌شده در ۷ روز: <b>{support['closed_7d']}</b>\n"
            f"کل تیکت‌ها: <b>{support['total']}</b>\n"
            f"درخواست جایزه معلق: <b>{support['pending_rewards']}</b>\n\n"
            "<b>تعامل کاربران</b>\n"
            f"هشدار قیمت فعال: <b>{engagement['active_price_alerts']}</b>\n"
            f"مأموریت تکمیل‌شده: <b>{engagement['completed_missions']}</b>\n"
            f"جوایز تحویل‌شده: <b>{engagement['delivered_rewards']}</b>\n"
            f"کمپین‌های ۷ روز اخیر: <b>{engagement['broadcasts_7d']}</b>\n"
            f"ارسال موفق کمپین: <b>{engagement['broadcast_sent_7d']}</b>\n"
            f"ارسال ناموفق کمپین: <b>{engagement['broadcast_failed_7d']}</b>"
        )

    if page == "signals":
        return (
            "📡 <b>داشبورد عملکرد سیگنال‌ها</b>\n\n"
            f"کل سیگنال‌ها: <b>{signals['total']}</b>\n"
            f"سیگنال فعال: <b>{signals['active']}</b>\n"
            f"سیگنال نهایی‌شده: <b>{signals['final']}</b>\n"
            f"برد محاسبه‌شده: <b>{signals['wins']}</b>\n"
            f"باخت محاسبه‌شده: <b>{signals['losses']}</b>\n"
            f"نرخ برد: <b>{signals['win_rate']:.1f}٪</b>\n"
            f"مجموع سود/زیان ثبت‌شده: <b>{signals['profit_percent_sum']:+.2f}٪</b>\n\n"
            "ℹ️ نرخ برد فقط از سیگنال‌هایی محاسبه می‌شود که نتیجه قابل تشخیص دارند."
        )

    if page == "system":
        return (
            "⚙️ <b>داشبورد سلامت سیستم</b>\n\n"
            f"نسخه ساختار دیتابیس: <b>{system['database_schema']}</b>\n"
            f"ادمین محدود فعال: <b>{system['delegated_admins']}</b>\n"
            f"فعالیت ادمین در ۲۴ ساعت: <b>{system['admin_logs_24h']}</b>\n"
            f"آخرین فعالیت مدیریتی: <b>{display_dt(system.get('latest_admin_activity_at'))}</b>\n"
            f"آخرین ارسال همگانی: <b>{display_dt(engagement.get('latest_broadcast_at'))}</b>\n\n"
            f"درس‌ها: <b>{sales['lessons_total']}</b> | پولی: <b>{sales['paid_lessons']}</b>\n"
            f"کد تخفیف فعال: <b>{snapshot['discounts']['active']}</b>\n"
            f"بکاپ موجود: <b>{snapshot['backups']['count']}</b>\n"
            f"آخرین بکاپ: <b>{display_dt(snapshot['backups'].get('latest_at'))}</b>"
        )

    return (
        "📊 <b>داشبورد مدیریت واقعی</b>\n"
        f"آخرین بروزرسانی: <b>{display_dt(snapshot.get('generated_at'))}</b>\n\n"
        "<b>💰 وضعیت مالی</b>\n"
        f"درآمد امروز: <b>{sales['total']['today']:,} تومان</b>\n"
        f"درآمد ۳۰ روز: <b>{sales['total']['days_30']:,} تومان</b>\n"
        f"پرداخت معلق: <b>{vip['pending_orders'] + sales['pending_education']}</b>\n\n"
        "<b>👥 کاربران و VIP</b>\n"
        f"کل کاربران: <b>{users['total']:,}</b> | جدید امروز: <b>{users['new_today']}</b>\n"
        f"فعال ۲۴ ساعت: <b>{users['active_24h']}</b> | فعال ۷ روز: <b>{users['active_7d']}</b>\n"
        f"VIP فعال: <b>{vip['active']}</b> | رو به انقضا: <b>{vip['expiring_7d']}</b>\n"
        f"نرخ تبدیل VIP: <b>{users['conversion_rate']:.1f}٪</b>\n\n"
        "<b>🚨 مرکز اقدام</b>\n"
        f"تیکت باز: <b>{support['open']}</b> | معوق بالای ۲۴ ساعت: <b>{support['stale_24h']}</b>\n"
        f"درخواست جایزه: <b>{support['pending_rewards']}</b>\n"
        "<b>📡 عملکرد سیگنال</b>\n"
        f"فعال: <b>{signals['active']}</b> | نهایی: <b>{signals['final']}</b> | نرخ برد: <b>{signals['win_rate']:.1f}٪</b>"
    )


def _dashboard_snapshot() -> dict[str, Any]:
    db = load_db()
    snapshot = admin_dashboard_snapshot(db, timezone=SETTINGS.timezone)
    snapshot["discounts"] = {
        "active": sum(
            1
            for row in db.get("discount_codes", {}).values()
            if isinstance(row, dict) and row.get("status") == "active"
        )
    }
    try:
        backups = list_payload_backups(SETTINGS.backup_dir)
        latest_backup = backups[0] if backups else None
        latest_at = datetime.fromtimestamp(latest_backup.stat().st_mtime, tz=UTC).isoformat() if latest_backup else None
    except OSError:
        logger.exception("Could not read backup metadata for dashboard")
        backups = []
        latest_at = None
    snapshot["backups"] = {"count": len(backups), "latest_at": latest_at}
    return snapshot


async def _render_admin_dashboard(query: Any, page: str) -> None:
    allowed_pages = {"overview", "sales", "users", "support", "signals", "system"}
    normalized = page if page in allowed_pages else "overview"
    snapshot = _dashboard_snapshot()
    await edit(query, _dashboard_text(snapshot, normalized), _dashboard_rows(query.from_user.id, normalized))


async def a_dashboard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_DASHBOARD):
        return
    query = update.callback_query
    await query.answer()
    await _render_admin_dashboard(query, "overview")


async def admin_dashboard_page(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_DASHBOARD):
        return
    query = update.callback_query
    await query.answer()
    page = query.data.split(":", 1)[1] if ":" in query.data else "overview"
    await _render_admin_dashboard(query, page)


async def a_logs(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_AUDIT_LOGS):
        return
    query = update.callback_query
    await query.answer()
    logs = load_db().get("admin_logs", [])[-15:]
    lines = ["📜 <b>آخرین رویدادهای مدیریتی</b>", ""]
    for item in reversed(logs):
        lines.append(
            f"• {display_dt(item.get('created_at'))} | <code>{esc(item.get('admin_id'))}</code> | {esc(item.get('action'))} | {esc(item.get('details', ''))}"
        )
    if not logs:
        lines.append("لاگی ثبت نشده است.")
    await edit(query, "\n".join(lines), back("admin_home"))


async def a_leaderboard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_LEADERBOARD):
        return
    query = update.callback_query
    await query.answer()
    db = load_db()
    top = sorted(db.get("user_points", {}).items(), key=lambda item: (-int(item[1]), item[0]))[:20]
    lines = ["🏆 <b>لیدربورد مدیریتی TOP 20</b>", ""]
    for index, (uid, points) in enumerate(top, start=1):
        user = db.get("users", {}).get(str(uid), {})
        name = user.get("username") or user.get("first_name") or uid
        lines.append(f"{index}. {esc(name)} — <code>{esc(uid)}</code> — <b>{int(points)}</b>")
    if not top:
        lines.append("هنوز امتیازی ثبت نشده است.")
    await edit(query, "\n".join(lines), back("admin_home"))


async def a_contest_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_CONTEST_STATS):
        return
    query = update.callback_query
    await query.answer()
    db = load_db()
    price_contests = db.get("contests", [])
    chart = db.get("chart_contest", {})
    candle = db.get("candle_contest", {})
    total_price_participants = sum(len(item.get("participants", {})) for item in price_contests)
    await edit(
        query,
        "📊 <b>آمار مسابقات</b>\n\n"
        f"🎯 مسابقات قیمت: <b>{len(price_contests)}</b>\n"
        f"👥 مجموع شرکت قیمت: <b>{total_price_participants}</b>\n"
        f"📊 وضعیت چارت: <b>{esc(chart.get('status', 'ندارد'))}</b> — {len(chart.get('answers', {}))} پاسخ\n"
        f"🕯 وضعیت کندل: <b>{esc(candle.get('status', 'ندارد'))}</b> — {len(candle.get('answers', {}))} پاسخ",
        back("admin_home"),
    )


async def a_reward_requests(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_REWARD_REQUESTS):
        return
    query = update.callback_query
    await query.answer()
    requests = [item for item in reversed(load_db().get("reward_requests", [])) if item.get("status") == "pending"][:30]
    if not requests:
        await edit(query, "🎁 درخواست جایزه معلقی وجود ندارد.", back("admin_home"))
        return
    rows = [
        [InlineKeyboardButton(f"✅ #{item['id']} | {item['reward_name']} | {item['user_id']}", callback_data=f"reward_done:{item['id']}")]
        for item in requests
    ]
    rows += back("admin_home")
    await edit(query, "🎁 <b>درخواست‌های جایزه</b>", rows)


async def reward_done(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_REWARD_REQUESTS):
        return
    query = update.callback_query
    await query.answer()
    try:
        request_id = int(query.data.split(":", 1)[1])
    except ValueError:
        await query.answer("شناسه نامعتبر است.", show_alert=True)
        return

    def done(db: dict):
        item = next((item for item in db.get("reward_requests", []) if int(item.get("id", -1)) == request_id), None)
        if not item or item.get("status") != "pending":
            return None
        item.update({"status": "completed", "completed_at": utc_iso(), "completed_by": query.from_user.id})
        update_reward_status(db, request_id, "delivered")
        audit(db, query.from_user.id, "reward_completed", str(request_id))
        return dict(item)

    item = with_db(done)
    if not item:
        await query.answer("درخواست قبلاً پردازش شده است.", show_alert=True)
        return
    try:
        await _telegram_request_with_button_fallback(context.bot.send_message, int(item["user_id"]), f"✅ درخواست جایزه «{item['reward_name']}» توسط ادمین انجام شد.")
    except TelegramError:
        logger.exception("Could not notify reward user")
    await edit(query, "✅ درخواست جایزه انجام‌شده ثبت شد.", back("a_reward_requests"))


# ───────────────────── Sales funnel, VIP plans and campaigns ─────────────────
def _funnel_percent(current: int, previous: int) -> float:
    return current / max(1, previous) * 100


async def a_sales_funnel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_DASHBOARD):
        return
    query = update.callback_query
    await query.answer()
    try:
        days = int(str(query.data or "").split(":", 1)[1]) if ":" in str(query.data or "") else 30
    except ValueError:
        days = 30
    snapshot = sales_funnel_snapshot(load_db(), days=days)
    counts = snapshot["counts"]
    stages = [
        ("ورود به ربات", "entered"),
        ("مشاهده VIP", "vip_viewed"),
        ("انتخاب پلن", "plan_selected"),
        ("شروع پرداخت", "checkout_started"),
        ("ثبت سفارش", "order_created"),
        ("تأیید خرید", "approved"),
    ]
    lines = [f"📈 <b>قیف فروش اشتراک — {days} روز اخیر</b>", ""]
    previous = None
    for title, key in stages:
        value = int(counts.get(key, 0) or 0)
        conversion = "" if previous is None else f" | تبدیل: <b>{_funnel_percent(value, previous):.1f}٪</b>"
        lines.append(f"• {title}: <b>{value}</b>{conversion}")
        previous = value
    lines.extend([
        "",
        f"🟠 خرید رهاشده: <b>{len(snapshot.get('abandoned_users', []))}</b>",
        f"🟡 بازدید بدون انتخاب پلن: <b>{len(snapshot.get('viewer_dropoff_users', []))}</b>",
        f"⏳ سفارش معلق: <b>{int(snapshot.get('pending_orders', 0))}</b>",
        f"❌ سفارش ردشده: <b>{int(snapshot.get('rejected_orders', 0))}</b>",
    ])
    rows = [
        [InlineKeyboardButton("۷ روز", callback_data="a_sales_funnel:7"), InlineKeyboardButton("۳۰ روز", callback_data="a_sales_funnel:30"), InlineKeyboardButton("۹۰ روز", callback_data="a_sales_funnel:90")],
        [InlineKeyboardButton("🧩 پلن‌ساز", callback_data="a_vip_plans"), InlineKeyboardButton("🌐 کمپین تخفیف", callback_data="a_public_discounts")],
    ]
    if _has_admin_permission(query.from_user.id, PERMISSION_CRM):
        rows.append([
            InlineKeyboardButton("🟠 کاربران خرید رهاشده", callback_data=f"funnel_users:abandoned:{days}:0"),
            InlineKeyboardButton("🟡 بازدید بدون انتخاب", callback_data=f"funnel_users:viewers:{days}:0"),
        ])
    rows.append([InlineKeyboardButton("↩️ فروش و اشتراک", callback_data="admin_cat:sales")])
    await edit(query, "\n".join(lines), rows)


async def sales_funnel_users(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_CRM):
        return
    query = update.callback_query
    await query.answer()
    _, kind, days_text, page_text = str(query.data).split(":", 3)
    days = int(days_text)
    page = max(0, int(page_text))
    snapshot = sales_funnel_snapshot(load_db(), days=days)
    source_key = "abandoned_users" if kind == "abandoned" else "viewer_dropoff_users"
    user_ids = [str(uid) for uid in snapshot.get(source_key, [])]
    page_size = 10
    total_pages = max(1, (len(user_ids) + page_size - 1) // page_size)
    page = min(page, total_pages - 1)
    selected = user_ids[page * page_size:(page + 1) * page_size]
    db = load_db()
    rows: list[list[InlineKeyboardButton]] = []
    lines = [
        "🟠 <b>خریدهای رهاشده</b>" if kind == "abandoned" else "🟡 <b>بازدید بدون انتخاب پلن</b>",
        "",
        f"بازه: <b>{days} روز</b> | تعداد: <b>{len(user_ids)}</b>",
        "",
    ]
    for uid in selected:
        user = db.get("users", {}).get(uid, {})
        name = str(user.get("first_name") or user.get("username") or uid)
        lines.append(f"• {esc(name)} — <code>{uid}</code>")
        rows.append([InlineKeyboardButton(f"👤 {name} · {uid}"[:62], callback_data=f"crm_open:{uid}")])
    if not selected:
        lines.append("کاربری در این گروه نیست.")
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton("◀️ قبلی", callback_data=f"funnel_users:{kind}:{days}:{page - 1}"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton("بعدی ▶️", callback_data=f"funnel_users:{kind}:{days}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton("↩️ قیف فروش", callback_data=f"a_sales_funnel:{days}")])
    await edit(query, "\n".join(lines), rows)


def _vip_plan_admin_text(plan: dict[str, Any]) -> str:
    audience_labels = {"all": "همه", "new": "فقط مشتری جدید", "renewal": "فقط تمدید"}
    features = "، ".join(str(item) for item in plan.get("features", [])[:8]) or "تعریف نشده"
    limit = int(plan.get("sales_limit", 0) or 0)
    return (
        f"🧩 <b>{esc(plan.get('name'))}</b>\n\n"
        f"شناسه: <code>{int(plan.get('id', 0) or 0)}</code>\n"
        f"قیمت: <b>{int(plan.get('price', 0) or 0):,} تومان</b>\n"
        f"قیمت قبل: <b>{int(plan.get('original_price', 0) or 0):,}</b>\n"
        f"مدت: <b>{int(plan.get('duration_days', 0) or 0)} روز</b>\n"
        f"مخاطب: <b>{audience_labels.get(str(plan.get('audience')), plan.get('audience'))}</b>\n"
        f"وضعیت: <b>{'فعال' if plan.get('active', True) else 'غیرفعال'}</b> | ویژه: <b>{'بله' if plan.get('highlight') else 'خیر'}</b>\n"
        f"فروش: <b>{int(plan.get('sales_count', 0) or 0)}</b> / <b>{limit if limit else 'نامحدود'}</b>\n"
        f"شروع: <code>{esc(plan.get('starts_at') or 'همین حالا')}</code>\n"
        f"پایان: <code>{esc(plan.get('ends_at') or 'بدون محدودیت')}</code>\n\n"
        f"امکانات: {esc(features)}\n\n"
        f"{esc(plan.get('description') or '')}"
    )


def _vip_plan_admin_rows(plan_id: int) -> list[list[InlineKeyboardButton]]:
    return [
        [InlineKeyboardButton("✏️ ویرایش پلن", callback_data=f"vip_plan_edit_menu:{plan_id}")],
        [InlineKeyboardButton("⏯ فعال/غیرفعال", callback_data=f"vip_plan_toggle:{plan_id}"), InlineKeyboardButton("⭐ ویژه/عادی", callback_data=f"vip_plan_highlight:{plan_id}")],
        [InlineKeyboardButton("👥 تغییر گروه مخاطب", callback_data=f"vip_plan_audience_cycle:{plan_id}")],
        [InlineKeyboardButton("🗑 حذف پلن", callback_data=f"vip_plan_delete:{plan_id}")],
        [InlineKeyboardButton("↩️ فهرست پلن‌ها", callback_data="a_vip_plans")],
    ]


def _vip_plan_list_payload(db: dict[str, Any]) -> tuple[str, list[list[InlineKeyboardButton]]]:
    plans = ensure_vip_plans(db)
    rows = [[InlineKeyboardButton(_vip_plan_label(plan), callback_data=f"vip_plan_admin:{int(plan['id'])}")] for plan in sorted(plans, key=lambda row: int(row.get("sort_order", 100) or 100))]
    rows.extend([
        [InlineKeyboardButton("➕ ساخت پلن جدید", callback_data="vip_plan_add")],
        [InlineKeyboardButton("💳 تنظیمات روش‌های پرداخت", callback_data="a_vip_settings")],
        [InlineKeyboardButton("↩️ فروش و اشتراک", callback_data="admin_cat:sales")],
    ])
    active = sum(1 for plan in plans if plan.get("active", True))
    return f"🧩 <b>پلن‌ساز حرفه‌ای VIP</b>\n\nکل پلن‌ها: <b>{len(plans)}</b> | فعال: <b>{active}</b>\nیک پلن را برای مدیریت انتخاب کنید.", rows


async def a_vip_plans(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_VIP_SETTINGS):
        return
    query = update.callback_query
    await query.answer()
    text_value, rows = _vip_plan_list_payload(load_db())
    await edit(query, text_value, rows)


async def vip_plan_admin_view(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_VIP_SETTINGS):
        return
    query = update.callback_query
    await query.answer()
    plan_id = int(str(query.data).split(":", 1)[1])
    plan = get_vip_plan(load_db(), plan_id)
    if not plan:
        await edit(query, "پلن پیدا نشد.", [[InlineKeyboardButton("↩️ فهرست پلن‌ها", callback_data="a_vip_plans")]])
        return
    await edit(query, _vip_plan_admin_text(plan), _vip_plan_admin_rows(plan_id))


async def vip_plan_edit_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_VIP_SETTINGS):
        return
    query = update.callback_query
    await query.answer()
    plan_id = int(str(query.data).split(":", 1)[1])
    plan = get_vip_plan(load_db(), plan_id)
    if not plan:
        await edit(query, "پلن پیدا نشد.", [[InlineKeyboardButton("↩️ پلن‌ها", callback_data="a_vip_plans")]])
        return
    rows = [
        [InlineKeyboardButton("نام", callback_data=f"vip_plan_edit:{plan_id}:name"), InlineKeyboardButton("توضیح", callback_data=f"vip_plan_edit:{plan_id}:description")],
        [InlineKeyboardButton("قیمت", callback_data=f"vip_plan_edit:{plan_id}:price"), InlineKeyboardButton("قیمت قبل", callback_data=f"vip_plan_edit:{plan_id}:original_price")],
        [InlineKeyboardButton("مدت", callback_data=f"vip_plan_edit:{plan_id}:duration_days"), InlineKeyboardButton("سقف فروش", callback_data=f"vip_plan_edit:{plan_id}:sales_limit")],
        [InlineKeyboardButton("امکانات", callback_data=f"vip_plan_edit:{plan_id}:features"), InlineKeyboardButton("بازه زمانی", callback_data=f"vip_plan_edit:{plan_id}:window")],
        [InlineKeyboardButton("↩️ جزئیات پلن", callback_data=f"vip_plan_admin:{plan_id}")],
    ]
    await edit(query, f"✏️ <b>ویرایش {esc(plan.get('name'))}</b>\n\nفیلد موردنظر را انتخاب کنید.", rows)


async def vip_plan_edit_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_VIP_SETTINGS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    _, plan_id_text, field = str(query.data).split(":", 2)
    plan_id = int(plan_id_text)
    if not get_vip_plan(load_db(), plan_id):
        await edit(query, "پلن پیدا نشد.", [[InlineKeyboardButton("↩️ پلن‌ها", callback_data="a_vip_plans")]])
        return ConversationHandler.END
    prompts = {
        "name": "نام جدید پلن را وارد کنید.",
        "description": "توضیح جدید را وارد کنید؛ برای خالی‌کردن <code>-</code> بفرستید.",
        "price": "قیمت جدید را به تومان وارد کنید.",
        "original_price": "قیمت قبل را وارد کنید؛ برای حذف قیمت قبلی <code>0</code> بفرستید.",
        "duration_days": "مدت جدید را به روز وارد کنید.",
        "sales_limit": "سقف فروش جدید را وارد کنید؛ برای نامحدود <code>0</code> بفرستید.",
        "features": "امکانات جدید را با ویرگول جدا کنید؛ برای خالی‌کردن <code>-</code> بفرستید.",
        "window": "بازه جدید را با قالب <code>شروع | پایان</code> بفرستید؛ برای بدون محدودیت <code>- | -</code> بفرستید.",
    }
    if field not in prompts:
        await query.answer("فیلد نامعتبر است", show_alert=True)
        return ConversationHandler.END
    context.user_data["vip_plan_edit"] = {"plan_id": plan_id, "field": field}
    await edit(query, f"✏️ <b>ویرایش پلن</b>\n\n{prompts[field]}", [[InlineKeyboardButton("↩️ لغو", callback_data=f"vip_plan_edit_menu:{plan_id}")]])
    return VIP_PLAN_EDIT_INPUT


async def vip_plan_edit_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    state = dict(context.user_data.get("vip_plan_edit") or {})
    try:
        plan_id = int(state["plan_id"])
        field = str(state["field"])
    except (KeyError, TypeError, ValueError):
        await reply(update, "❌ اطلاعات ویرایش از دست رفته است.", [[InlineKeyboardButton("↩️ پلن‌ها", callback_data="a_vip_plans")]])
        return ConversationHandler.END
    raw = str(update.effective_message.text or "").strip()
    try:
        if field in {"price", "original_price", "duration_days", "sales_limit"}:
            value: Any = int(_ascii_digits(raw).replace(",", ""))
        elif field == "features":
            value = [] if raw in {"", "-"} else [part.strip() for part in re.split(r"[,،]", raw) if part.strip()]
        elif field == "description":
            value = "" if raw == "-" else raw
        elif field == "window":
            parts = [part.strip() for part in raw.split("|", 1)]
            if len(parts) != 2:
                raise ValueError("شروع و پایان باید با | جدا شوند")
            value = {
                "starts_at": None if parts[0] in {"", "-"} else parts[0],
                "ends_at": None if parts[1] in {"", "-"} else parts[1],
            }
        else:
            value = raw
        row = with_db(lambda db: update_vip_plan(db, plan_id, field, value))
        with_db(lambda db: audit(db, update.effective_user.id, "vip_plan_edit", f"{plan_id}:{field}"))
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return VIP_PLAN_EDIT_INPUT
    context.user_data.pop("vip_plan_edit", None)
    await reply(update, "✅ پلن ویرایش شد.", [[InlineKeyboardButton("مشاهده پلن", callback_data=f"vip_plan_admin:{row['id']}")]])
    return ConversationHandler.END


async def vip_plan_audience_cycle_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_VIP_SETTINGS):
        return
    query = update.callback_query
    plan_id = int(str(query.data).split(":", 1)[1])
    row = with_db(lambda db: cycle_vip_plan_audience(db, plan_id))
    labels = {"all": "همه کاربران", "new": "مشتری جدید", "renewal": "تمدید"}
    await query.answer(f"مخاطب: {labels.get(str(row.get('audience')), row.get('audience'))}", show_alert=True)
    await edit(query, _vip_plan_admin_text(row), _vip_plan_admin_rows(plan_id))


async def vip_plan_edit_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.pop("vip_plan_edit", None)
    await vip_plan_edit_menu(update, context)
    return ConversationHandler.END


async def vip_plan_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_VIP_SETTINGS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    await edit(
        query,
        "➕ <b>ساخت پلن VIP</b>\n\n"
        "برای راحتی مدیریت، ساخت مرحله‌ای پیشنهاد می‌شود. ورود سریع هم برای ادمین‌های باتجربه باقی مانده است.",
        [
            [InlineKeyboardButton("🧭 ساخت مرحله‌ای", callback_data="vip_plan_wizard")],
            [InlineKeyboardButton("⚡ ورود سریع در یک پیام", callback_data="vip_plan_quick")],
            [InlineKeyboardButton("↩️ فهرست پلن‌ها", callback_data="a_vip_plans")],
        ],
    )
    return ConversationHandler.END


async def vip_plan_quick_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_VIP_SETTINGS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    await edit(
        query,
        "⚡ <b>ورود سریع پلن حرفه‌ای</b>\n\n"
        "اطلاعات را در یک خط و با جداکننده <code>|</code> بفرستید:\n"
        "<code>نام | قیمت | روز | مخاطب | قیمت قبل | سقف فروش | ویژه | امکانات | توضیح | شروع | پایان</code>\n\n"
        "مخاطب: <code>all</code>، <code>new</code> یا <code>renewal</code>\n"
        "ویژه: <code>yes</code> یا <code>no</code>\n"
        "امکانات با ویرگول جدا شوند. برای موارد اختیاری <code>-</code> بگذارید.\n"
        "زمان‌ها باید ISO باشند؛ مثال <code>2026-07-01T12:00:00+03:30</code>.\n\n"
        "نمونه:\n<code>VIP سه ماهه | 2500000 | 90 | all | 3000000 | 100 | yes | سیگنال ویژه,پشتیبانی VIP | پلن اقتصادی سه ماهه | - | -</code>",
        back("a_vip_plans"),
    )
    return VIP_PLAN_INPUT


async def vip_plan_wizard_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_VIP_SETTINGS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    context.user_data["vip_plan_draft"] = {}
    await edit(query, "🧩 <b>مرحله ۱ از ۱۰</b>\nنام پلن را وارد کنید؛ مثال: <code>VIP سه ماهه</code>", back("a_vip_plans"))
    return VIP_PLAN_NAME_INPUT


async def vip_plan_wizard_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    value = str(update.effective_message.text or "").strip()
    if len(value) < 2:
        await reply(update, "❌ نام پلن باید حداقل دو کاراکتر باشد.")
        return VIP_PLAN_NAME_INPUT
    context.user_data.setdefault("vip_plan_draft", {})["name"] = value[:80]
    await reply(update, "🧩 <b>مرحله ۲ از ۱۰</b>\nقیمت پلن را به تومان وارد کنید؛ مثال: <code>2500000</code>", back("a_vip_plans"))
    return VIP_PLAN_PRICE_INPUT


async def vip_plan_wizard_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        value = int(_ascii_digits(str(update.effective_message.text or "")).replace(",", ""))
        if value < 0:
            raise ValueError
    except ValueError:
        await reply(update, "❌ قیمت معتبر وارد کنید.")
        return VIP_PLAN_PRICE_INPUT
    context.user_data.setdefault("vip_plan_draft", {})["price"] = value
    await reply(update, "🧩 <b>مرحله ۳ از ۱۰</b>\nمدت پلن را به روز وارد کنید؛ مثال: <code>90</code>", back("a_vip_plans"))
    return VIP_PLAN_DAYS_INPUT


async def vip_plan_wizard_days(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        value = int(_ascii_digits(str(update.effective_message.text or "")))
        if not 1 <= value <= 3650:
            raise ValueError
    except ValueError:
        await reply(update, "❌ مدت باید بین ۱ تا ۳۶۵۰ روز باشد.")
        return VIP_PLAN_DAYS_INPUT
    context.user_data.setdefault("vip_plan_draft", {})["duration_days"] = value
    await reply(
        update,
        "🧩 <b>مرحله ۴ از ۱۰</b>\nاین پلن برای چه کاربرانی نمایش داده شود؟",
        [
            [InlineKeyboardButton("👥 همه کاربران", callback_data="vip_plan_audience:all")],
            [InlineKeyboardButton("🆕 فقط مشتری جدید", callback_data="vip_plan_audience:new")],
            [InlineKeyboardButton("♻️ فقط تمدید", callback_data="vip_plan_audience:renewal")],
            [InlineKeyboardButton("↩️ لغو", callback_data="a_vip_plans")],
        ],
    )
    return VIP_PLAN_AUDIENCE_INPUT


async def vip_plan_wizard_audience(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    audience = str(query.data).split(":", 1)[1]
    if audience not in {"all", "new", "renewal"}:
        await query.answer("مخاطب نامعتبر است", show_alert=True)
        return VIP_PLAN_AUDIENCE_INPUT
    context.user_data.setdefault("vip_plan_draft", {})["audience"] = audience
    await edit(query, "🧩 <b>مرحله ۵ از ۱۰</b>\nقیمت قبل از تخفیف را وارد کنید یا برای نداشتن قیمت قبلی <code>-</code> بفرستید.", back("a_vip_plans"))
    return VIP_PLAN_ORIGINAL_INPUT


async def vip_plan_wizard_original(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    raw = str(update.effective_message.text or "").strip()
    try:
        value = 0 if raw in {"", "-"} else int(_ascii_digits(raw).replace(",", ""))
        if value < 0:
            raise ValueError
    except ValueError:
        await reply(update, "❌ قیمت قبلی معتبر نیست؛ عدد یا خط تیره بفرستید.")
        return VIP_PLAN_ORIGINAL_INPUT
    context.user_data.setdefault("vip_plan_draft", {})["original_price"] = value
    await reply(update, "🧩 <b>مرحله ۶ از ۱۰</b>\nسقف فروش را وارد کنید؛ برای نامحدود <code>0</code> بفرستید.", back("a_vip_plans"))
    return VIP_PLAN_LIMIT_INPUT


async def vip_plan_wizard_limit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        value = int(_ascii_digits(str(update.effective_message.text or "")))
        if value < 0:
            raise ValueError
    except ValueError:
        await reply(update, "❌ سقف فروش باید صفر یا یک عدد مثبت باشد.")
        return VIP_PLAN_LIMIT_INPUT
    context.user_data.setdefault("vip_plan_draft", {})["sales_limit"] = value
    await reply(
        update,
        "🧩 <b>مرحله ۷ از ۱۰</b>\nآیا این پلن به‌عنوان پیشنهاد ویژه نمایش داده شود؟",
        [
            [InlineKeyboardButton("⭐ بله، ویژه", callback_data="vip_plan_featured:yes"), InlineKeyboardButton("عادی", callback_data="vip_plan_featured:no")],
            [InlineKeyboardButton("↩️ لغو", callback_data="a_vip_plans")],
        ],
    )
    return VIP_PLAN_HIGHLIGHT_INPUT


async def vip_plan_wizard_highlight(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    value = str(query.data).split(":", 1)[1]
    context.user_data.setdefault("vip_plan_draft", {})["highlight"] = value == "yes"
    await edit(query, "🧩 <b>مرحله ۸ از ۱۰</b>\nامکانات پلن را با ویرگول جدا کنید؛ مثال: <code>سیگنال ویژه، پشتیبانی VIP</code>\nبرای نداشتن مورد <code>-</code> بفرستید.", back("a_vip_plans"))
    return VIP_PLAN_FEATURES_INPUT


async def vip_plan_wizard_features(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    raw = str(update.effective_message.text or "").strip()
    features = [] if raw in {"", "-"} else [part.strip() for part in re.split(r"[,،]", raw) if part.strip()]
    context.user_data.setdefault("vip_plan_draft", {})["features"] = features[:10]
    await reply(update, "🧩 <b>مرحله ۹ از ۱۰</b>\nتوضیح کوتاه پلن را بنویسید یا <code>-</code> بفرستید.", back("a_vip_plans"))
    return VIP_PLAN_DESCRIPTION_INPUT


async def vip_plan_wizard_description(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    raw = str(update.effective_message.text or "").strip()
    context.user_data.setdefault("vip_plan_draft", {})["description"] = "" if raw == "-" else raw[:500]
    await reply(
        update,
        "🧩 <b>مرحله ۱۰ از ۱۰</b>\nبازه نمایش را با قالب زیر بفرستید:\n"
        "<code>شروع | پایان</code>\n"
        "برای شروع فوری یا پایان نامحدود از <code>-</code> استفاده کنید.\n"
        "مثال: <code>- | 2026-08-01T23:59:00+03:30</code>\n"
        "برای بدون محدودیت کامل: <code>- | -</code>",
        back("a_vip_plans"),
    )
    return VIP_PLAN_WINDOW_INPUT


async def vip_plan_wizard_window(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    parts = [part.strip() for part in str(update.effective_message.text or "").split("|", 1)]
    if len(parts) != 2:
        await reply(update, "❌ زمان شروع و پایان را با یک علامت | جدا کنید.")
        return VIP_PLAN_WINDOW_INPUT
    starts, ends = parts
    draft = dict(context.user_data.get("vip_plan_draft") or {})
    try:
        row = with_db(lambda db: create_vip_plan(
            db,
            name=draft["name"],
            price=int(draft["price"]),
            duration_days=int(draft["duration_days"]),
            audience=str(draft.get("audience") or "all"),
            original_price=int(draft.get("original_price", 0) or 0),
            sales_limit=int(draft.get("sales_limit", 0) or 0),
            highlight=bool(draft.get("highlight")),
            features=list(draft.get("features") or []),
            description=str(draft.get("description") or ""),
            starts_at=None if starts in {"", "-"} else starts,
            ends_at=None if ends in {"", "-"} else ends,
            created_by=update.effective_user.id,
        ))
        with_db(lambda db: audit(db, update.effective_user.id, "vip_plan_create", str(row["id"])))
    except (KeyError, ValueError) as exc:
        await reply(update, f"❌ {esc(exc)}")
        return VIP_PLAN_WINDOW_INPUT
    context.user_data.pop("vip_plan_draft", None)
    await reply(update, f"✅ پلن <b>{esc(row['name'])}</b> ساخته شد.", [[InlineKeyboardButton("مدیریت پلن", callback_data=f"vip_plan_admin:{row['id']}")], [InlineKeyboardButton("↩️ فهرست پلن‌ها", callback_data="a_vip_plans")]])
    return ConversationHandler.END


async def vip_plan_add_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_VIP_SETTINGS):
        return ConversationHandler.END
    parts = [part.strip() for part in str(update.effective_message.text or "").split("|")]
    if len(parts) != 11:
        await reply(update, "❌ دقیقاً ۱۱ بخش لازم است. قالب را دوباره بررسی کنید.", back("a_vip_plans"))
        return VIP_PLAN_INPUT
    try:
        name, price, days, audience, original, limit, highlight, features, description, starts, ends = parts
        row = with_db(lambda db: create_vip_plan(
            db,
            name=name,
            price=int(_ascii_digits(price).replace(",", "")),
            duration_days=int(_ascii_digits(days)),
            audience=audience.lower(),
            original_price=0 if original in {"", "-"} else int(_ascii_digits(original).replace(",", "")),
            sales_limit=0 if limit in {"", "-"} else int(_ascii_digits(limit).replace(",", "")),
            highlight=highlight.lower() in {"yes", "true", "1", "بله"},
            features=[item.strip() for item in features.split(",") if item.strip()] if features not in {"", "-"} else [],
            description="" if description == "-" else description,
            starts_at=None if starts in {"", "-"} else starts,
            ends_at=None if ends in {"", "-"} else ends,
            created_by=update.effective_user.id,
        ))
        with_db(lambda db: audit(db, update.effective_user.id, "vip_plan_create", str(row["id"])))
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return VIP_PLAN_INPUT
    await reply(update, f"✅ پلن <b>{esc(row['name'])}</b> ساخته شد.", [[InlineKeyboardButton("مدیریت پلن", callback_data=f"vip_plan_admin:{row['id']}")]])
    return ConversationHandler.END


async def vip_plan_toggle_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_VIP_SETTINGS):
        return
    query = update.callback_query
    plan_id = int(str(query.data).split(":", 1)[1])
    row = with_db(lambda db: toggle_vip_plan(db, plan_id))
    await query.answer("پلن فعال شد" if row.get("active") else "پلن غیرفعال شد", show_alert=True)
    await edit(query, _vip_plan_admin_text(row), _vip_plan_admin_rows(plan_id))


async def vip_plan_highlight_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_VIP_SETTINGS):
        return
    query = update.callback_query
    plan_id = int(str(query.data).split(":", 1)[1])
    row = with_db(lambda db: toggle_vip_plan_highlight(db, plan_id))
    await query.answer("پلن ویژه شد" if row.get("highlight") else "حالت ویژه برداشته شد", show_alert=True)
    await edit(query, _vip_plan_admin_text(row), _vip_plan_admin_rows(plan_id))


async def vip_plan_delete_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_VIP_SETTINGS):
        return
    query = update.callback_query
    plan_id = int(str(query.data).split(":", 1)[1])
    try:
        deleted = with_db(lambda db: delete_vip_plan(db, plan_id))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await query.answer("پلن حذف شد" if deleted else "پلن پیدا نشد", show_alert=True)
    text_value, rows = _vip_plan_list_payload(load_db())
    await edit(query, text_value, rows)


async def a_public_discounts(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_DISCOUNTS):
        return
    query = update.callback_query
    await query.answer()
    codes = with_db(lambda db: public_discount_codes(db))
    lines = ["🌐 <b>کدهای عمومی زمان‌دار</b>", "", "این کدها برای همه کاربران قابل استفاده‌اند، اما فقط ادمین آن‌ها را ایجاد و ارسال می‌کند.", ""]
    rows: list[list[InlineKeyboardButton]] = []
    for item in codes[:20]:
        state = str(item.get("status") or "")
        status = "✅" if state == "active" else "⏸" if state == "disabled" else "⌛️"
        lines.append(f"{status} <code>{esc(item.get('code'))}</code> | {int(item.get('percent', 0))}٪ | استفاده {int(item.get('used_count', 0))}/{int(item.get('max_uses', 0)) or '∞'} | پایان {display_dt(item.get('expires_at'))}")
        rows.append([InlineKeyboardButton(f"{status} {item.get('code')} — {item.get('percent')}٪", callback_data=f"public_discount_view:{item.get('code')}")])
    if not codes:
        lines.append("هنوز کد عمومی ساخته نشده است.")
    rows.extend([
        [InlineKeyboardButton("➕ ساخت کد عمومی", callback_data="public_discount_add")],
        [InlineKeyboardButton("↩️ فروش و اشتراک", callback_data="admin_cat:sales")],
    ])
    await edit(query, "\n".join(lines)[:3900], rows)


async def public_discount_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_DISCOUNTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    await edit(
        query,
        "🌐 <b>ساخت کد عمومی</b>\n\n"
        "برای ساخت سریع، فقط کد و درصد را وارد می‌کنید؛ کد همان لحظه فعال می‌شود و دقیقاً هفت روز بعد خودکار منقضی خواهد شد. "
        "ارسال کد فقط از پنل ادمین انجام می‌شود.",
        [
            [InlineKeyboardButton("⚡ ساخت خودکار ۷ روزه", callback_data="public_discount_quick")],
            [InlineKeyboardButton("🧭 تنظیمات پیشرفته", callback_data="public_discount_wizard")],
            [InlineKeyboardButton("↩️ کدهای عمومی", callback_data="a_public_discounts")],
        ],
    )
    return ConversationHandler.END


async def public_discount_quick_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_DISCOUNTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    await edit(
        query,
        "⚡ <b>ساخت خودکار کد هفت‌روزه</b>\n\n"
        "قالب: <code>کد | درصد</code>\n\n"
        "مثال: <code>WEEK20 | 20</code>\n\n"
        "کد بلافاصله فعال می‌شود، برای هر کاربر یک‌بار قابل استفاده است، سقف استفاده نامحدود دارد و بعد از ۷ روز خودکار منقضی می‌شود.",
        back("a_public_discounts"),
    )
    return PUBLIC_DISCOUNT_INPUT


async def public_discount_wizard_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_DISCOUNTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    context.user_data["public_discount_draft"] = {}
    await edit(query, "🌐 <b>مرحله ۱ از ۵</b>\nنام کد را وارد کنید؛ فقط حروف لاتین، عدد، خط تیره و زیرخط. مثال: <code>SUMMER20</code>", back("a_public_discounts"))
    return PUBLIC_CODE_INPUT


async def public_discount_wizard_code(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    raw = str(update.effective_message.text or "").strip().upper()
    clean = "".join(ch for ch in raw if ch.isalnum() or ch in {"-", "_"})
    if not 4 <= len(clean) <= 24:
        await reply(update, "❌ کد باید بین ۴ تا ۲۴ کاراکتر مجاز باشد.")
        return PUBLIC_CODE_INPUT
    if clean in load_db().get("discount_codes", {}):
        await reply(update, "❌ این کد قبلاً ساخته شده است.")
        return PUBLIC_CODE_INPUT
    context.user_data.setdefault("public_discount_draft", {})["code"] = clean
    await reply(update, "🌐 <b>مرحله ۲ از ۵</b>\nدرصد تخفیف را بین ۱ تا ۱۰۰ وارد کنید.", back("a_public_discounts"))
    return PUBLIC_PERCENT_INPUT


async def public_discount_wizard_percent(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        value = int(_ascii_digits(str(update.effective_message.text or "")))
        if not 1 <= value <= 100:
            raise ValueError
    except ValueError:
        await reply(update, "❌ درصد باید بین ۱ تا ۱۰۰ باشد.")
        return PUBLIC_PERCENT_INPUT
    context.user_data.setdefault("public_discount_draft", {})["percent"] = value
    await reply(
        update,
        "🌐 <b>مرحله ۳ از ۵</b>\nبازه زمانی را با قالب زیر بفرستید:\n"
        "<code>شروع | پایان</code>\n"
        "شروع فوری: <code>-</code>؛ پایان الزامی است.\n"
        "مثال: <code>- | 2026-08-01T23:59:00+03:30</code>",
        back("a_public_discounts"),
    )
    return PUBLIC_WINDOW_INPUT


async def public_discount_wizard_window(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    parts = [part.strip() for part in str(update.effective_message.text or "").split("|", 1)]
    if len(parts) != 2 or parts[1] in {"", "-"}:
        await reply(update, "❌ زمان پایان الزامی است و شروع/پایان باید با | جدا شوند.")
        return PUBLIC_WINDOW_INPUT
    starts, ends = parts
    from core.utils import parse_dt
    start_dt = parse_dt(starts) if starts not in {"", "-"} else utc_now()
    end_dt = parse_dt(ends)
    if start_dt is None or end_dt is None or end_dt <= start_dt:
        await reply(update, "❌ بازه زمانی نامعتبر است یا پایان قبل از شروع قرار دارد.")
        return PUBLIC_WINDOW_INPUT
    draft = context.user_data.setdefault("public_discount_draft", {})
    draft["starts_at"] = None if starts in {"", "-"} else starts
    draft["ends_at"] = ends
    await reply(update, "🌐 <b>مرحله ۴ از ۵</b>\nسقف کل استفاده را وارد کنید؛ برای نامحدود <code>0</code> بفرستید.", back("a_public_discounts"))
    return PUBLIC_MAX_USES_INPUT


async def public_discount_wizard_max_uses(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        value = int(_ascii_digits(str(update.effective_message.text or "")))
        if value < 0:
            raise ValueError
    except ValueError:
        await reply(update, "❌ سقف استفاده باید صفر یا عدد مثبت باشد.")
        return PUBLIC_MAX_USES_INPUT
    context.user_data.setdefault("public_discount_draft", {})["max_uses"] = value
    await reply(
        update,
        "🌐 <b>مرحله ۵ از ۵</b>\nآیا هر کاربر فقط یک‌بار بتواند از این کد استفاده کند؟",
        [
            [InlineKeyboardButton("✅ بله، یک‌بار", callback_data="public_user_limit:yes"), InlineKeyboardButton("♾ خیر", callback_data="public_user_limit:no")],
            [InlineKeyboardButton("↩️ لغو", callback_data="a_public_discounts")],
        ],
    )
    return PUBLIC_USER_LIMIT_INPUT


async def public_discount_wizard_user_limit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    choice = str(query.data).split(":", 1)[1]
    draft = dict(context.user_data.get("public_discount_draft") or {})
    try:
        row = with_db(lambda db: create_public_discount(
            db,
            code=str(draft["code"]),
            percent=int(draft["percent"]),
            starts_at=draft.get("starts_at"),
            ends_at=str(draft["ends_at"]),
            max_uses=int(draft.get("max_uses", 0) or 0),
            one_per_user=choice == "yes",
            created_by=query.from_user.id,
        ))
        with_db(lambda db: audit(db, query.from_user.id, "public_discount_create", row["code"]))
    except (KeyError, ValueError) as exc:
        await edit(query, f"❌ {esc(exc)}", back("a_public_discounts"))
        return ConversationHandler.END
    context.user_data.pop("public_discount_draft", None)
    await edit(
        query,
        f"✅ کد عمومی <code>{row['code']}</code> ساخته شد.\nارسال آن فقط از پنل ادمین انجام می‌شود.",
        [
            [InlineKeyboardButton("📣 مدیریت و ارسال کد", callback_data=f"public_discount_view:{row['code']}")],
            [InlineKeyboardButton("↩️ فهرست کدهای عمومی", callback_data="a_public_discounts")],
        ],
    )
    return ConversationHandler.END


async def public_discount_add_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_DISCOUNTS):
        return ConversationHandler.END
    parts = [part.strip() for part in str(update.effective_message.text or "").split("|")]
    if len(parts) != 2:
        await reply(update, "❌ قالب صحیح: <code>کد | درصد</code>\nمثال: <code>WEEK20 | 20</code>")
        return PUBLIC_DISCOUNT_INPUT
    try:
        code, percent = parts
        row = with_db(
            lambda db: create_weekly_public_discount(
                db,
                code=code,
                percent=int(_ascii_digits(percent)),
                created_by=update.effective_user.id,
            )
        )
        with_db(lambda db: audit(db, update.effective_user.id, "public_discount_create_weekly", row["code"]))
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return PUBLIC_DISCOUNT_INPUT
    await reply(
        update,
        f"✅ کد عمومی <code>{row['code']}</code> ساخته و فعال شد.\n"
        f"درصد: <b>{int(row['percent'])}٪</b>\n"
        f"انقضای خودکار: <b>{display_dt(row.get('expires_at'))}</b>",
        [[InlineKeyboardButton("مدیریت و ارسال کد", callback_data=f"public_discount_view:{row['code']}")]],
    )
    return ConversationHandler.END


def _public_discount_status_label(status: str) -> str:
    return {
        "active": "فعال",
        "disabled": "موقتاً غیرفعال",
        "expired": "منقضی‌شده",
    }.get(str(status or ""), str(status or "نامشخص"))


def _public_discount_detail_payload(item: dict[str, Any]) -> tuple[str, list[list[InlineKeyboardButton]]]:
    code = str(item.get("code") or "").upper()
    status = str(item.get("status") or "")
    text_value = (
        f"🌐 <b>کد عمومی {esc(code)}</b>\n\n"
        f"درصد: <b>{int(item.get('percent', 0))}٪</b>\n"
        f"وضعیت: <b>{esc(_public_discount_status_label(status))}</b>\n"
        f"شروع: {display_dt(item.get('starts_at'))}\n"
        f"پایان: {display_dt(item.get('expires_at'))}\n"
        f"استفاده: <b>{int(item.get('used_count', 0))}</b> / <b>{int(item.get('max_uses', 0)) or 'نامحدود'}</b>\n"
        f"هر کاربر یک‌بار: <b>{'بله' if item.get('one_per_user', True) else 'خیر'}</b>\n\n"
        "این کد در هیچ صفحه عمومی نمایش داده نمی‌شود و ارسال آن فقط توسط ادمین انجام می‌شود."
    )
    rows: list[list[InlineKeyboardButton]] = []
    if status != "expired":
        rows.append([InlineKeyboardButton("⏯ فعال/غیرفعال", callback_data=f"public_discount_toggle:{code}")])
        rows.append([InlineKeyboardButton("⛔ منقضی‌کردن فوری", callback_data=f"public_discount_expire:{code}")])
    if status == "active":
        rows.append([InlineKeyboardButton("📣 ارسال به همه کاربران", callback_data=f"public_discount_broadcast:{code}")])
        rows.append([InlineKeyboardButton("🎯 ارسال به گروه CRM", callback_data=f"public_discount_segment:{code}")])
    rows.append([InlineKeyboardButton("↩️ فهرست کدهای عمومی", callback_data="a_public_discounts")])
    return text_value, rows


async def public_discount_view(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_DISCOUNTS):
        return
    query = update.callback_query
    await query.answer()
    code = str(query.data).split(":", 1)[1].upper()
    # Calling public_discount_codes synchronizes automatic expiry before display.
    with_db(lambda db: public_discount_codes(db))
    item = load_db().get("discount_codes", {}).get(code)
    if not isinstance(item, dict) or item.get("scope") != "public":
        await edit(query, "کد عمومی پیدا نشد.", [[InlineKeyboardButton("↩️ فهرست کدهای عمومی", callback_data="a_public_discounts")]])
        return
    text_value, rows = _public_discount_detail_payload(item)
    await edit(query, text_value, rows)


async def public_discount_toggle_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_DISCOUNTS):
        return
    query = update.callback_query
    code = str(query.data).split(":", 1)[1]
    try:
        item = with_db(lambda db: toggle_public_discount(db, code))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await query.answer(f"وضعیت: {_public_discount_status_label(item['status'])}", show_alert=True)
    text_value, rows = _public_discount_detail_payload(item)
    await edit(query, text_value, rows)


async def public_discount_expire_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_DISCOUNTS):
        return
    query = update.callback_query
    code = str(query.data).split(":", 1)[1]
    try:
        item = with_db(lambda db: expire_public_discount(db, code, expired_by=query.from_user.id))
        with_db(lambda db: audit(db, query.from_user.id, "public_discount_expire", str(code).upper()))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await query.answer("کد فوراً منقضی شد", show_alert=True)
    text_value, rows = _public_discount_detail_payload(item)
    await edit(query, text_value, rows)


async def public_discount_segment_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_DISCOUNTS):
        return
    query = update.callback_query
    if not _has_admin_permission(query.from_user.id, PERMISSION_CRM):
        await query.answer("برای ارسال گروهی، دسترسی CRM لازم است.", show_alert=True)
        return
    await query.answer()
    code = str(query.data).split(":", 1)[1].upper()
    with_db(lambda db: public_discount_codes(db))
    item = load_db().get("discount_codes", {}).get(code)
    if not isinstance(item, dict) or item.get("scope") != "public" or item.get("status") != "active":
        await edit(query, "کد عمومی فعال پیدا نشد.", [[InlineKeyboardButton("↩️ کدهای عمومی", callback_data="a_public_discounts")]])
        return
    snapshot = with_db(crm_segment_snapshot)
    ordered = sorted(snapshot.items(), key=lambda pair: (-len(pair[1]), SEGMENT_LABELS.get(pair[0], pair[0])))
    rows: list[list[InlineKeyboardButton]] = []
    lines = [f"🎯 <b>ارسال کد {esc(code)} به گروه CRM</b>", "", "گروه مقصد را انتخاب کنید:", ""]
    for segment, members in ordered[:24]:
        label = SEGMENT_LABELS.get(segment, segment)
        lines.append(f"• {esc(label)}: <b>{len(members)}</b>")
        rows.append([InlineKeyboardButton(f"{label} · {len(members)}", callback_data=f"pdcseg:{code}:{segment}")])
    if not ordered:
        lines.append("گروه فعالی وجود ندارد.")
    rows.append([InlineKeyboardButton("↩️ مدیریت کد", callback_data=f"public_discount_view:{code}")])
    await edit(query, "\n".join(lines)[:3900], rows)


async def public_discount_segment_do(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_DISCOUNTS):
        return
    query = update.callback_query
    if not _has_admin_permission(query.from_user.id, PERMISSION_CRM):
        await query.answer("دسترسی CRM لازم است.", show_alert=True)
        return
    await query.answer("در حال ساخت صف…")
    _, code, segment = str(query.data).split(":", 2)
    code = code.upper()
    with_db(lambda current: public_discount_codes(current))
    db = load_db()
    item = db.get("discount_codes", {}).get(code)
    if not isinstance(item, dict) or item.get("scope") != "public" or item.get("status") != "active":
        await edit(query, "کد فعال نیست.", [[InlineKeyboardButton("↩️ کدهای عمومی", callback_data="a_public_discounts")]])
        return
    member_ids = with_db(crm_segment_snapshot).get(segment, [])
    recipients = [int(uid) for uid in member_ids if str(uid).isdigit()]
    if not recipients:
        await edit(query, "در این گروه کاربری وجود ندارد.", [[InlineKeyboardButton("↩️ انتخاب گروه", callback_data=f"public_discount_segment:{code}")]])
        return
    label = SEGMENT_LABELS.get(segment, segment)
    message = (
        f"🎉 <b>کد تخفیف عمومی {int(item.get('percent', 0))}٪</b>\n\n"
        f"کد: <code>{code}</code>\n"
        f"مهلت استفاده: <b>{display_dt(item.get('expires_at'))}</b>\n\n"
        "از بخش خرید اشتراک، پلن را انتخاب و این کد را وارد کنید."
    )
    job = with_db(lambda current: enqueue_broadcast(
        current,
        admin_id=query.from_user.id,
        segment=f"crm:{segment}:public_discount:{code}",
        recipients=recipients,
        message=message,
    ))
    with_db(lambda current: audit(current, query.from_user.id, "public_discount_segment_broadcast", f"{code}:{segment}:{job['id']}:{len(recipients)}"))
    await edit(
        query,
        f"✅ کد برای گروه <b>{esc(label)}</b> در صف قرار گرفت.\nشناسه صف: <code>{job['id']}</code>\nگیرندگان: <b>{len(recipients)}</b>",
        [[InlineKeyboardButton("📣 مشاهده صف ارسال", callback_data="broadcast_queue_panel"), InlineKeyboardButton("↩️ مدیریت کد", callback_data=f"public_discount_view:{code}")]],
    )


async def public_discount_broadcast_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_DISCOUNTS):
        return
    query = update.callback_query
    await query.answer()
    code = str(query.data).split(":", 1)[1].upper()
    with_db(lambda db: public_discount_codes(db))
    item = load_db().get("discount_codes", {}).get(code)
    if not isinstance(item, dict) or item.get("scope") != "public" or item.get("status") != "active":
        await query.answer("کد فعال پیدا نشد", show_alert=True)
        return
    count = len(load_db().get("users", {}))
    await edit(
        query,
        f"📣 کد <code>{code}</code> برای <b>{count}</b> کاربر در صف ارسال همگانی قرار بگیرد؟",
        [
            [InlineKeyboardButton("✅ تأیید و افزودن به صف", callback_data=f"public_discount_broadcast_do:{code}")],
            [InlineKeyboardButton("❌ انصراف", callback_data=f"public_discount_view:{code}")],
        ],
    )


async def public_discount_broadcast_do(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_DISCOUNTS):
        return
    query = update.callback_query
    await query.answer("در حال ساخت صف…")
    code = str(query.data).split(":", 1)[1].upper()
    with_db(lambda current: public_discount_codes(current))
    db = load_db()
    item = db.get("discount_codes", {}).get(code)
    if not isinstance(item, dict) or item.get("scope") != "public" or item.get("status") != "active":
        await query.answer("کد فعال نیست", show_alert=True)
        return
    recipients = [int(uid) for uid in db.get("users", {}) if str(uid).isdigit()]
    message = (
        f"🎉 <b>کد تخفیف عمومی {int(item.get('percent', 0))}٪</b>\n\n"
        f"کد: <code>{code}</code>\n"
        f"مهلت استفاده: <b>{display_dt(item.get('expires_at'))}</b>\n\n"
        "از بخش خرید اشتراک، پلن را انتخاب و این کد را وارد کنید."
    )
    job = with_db(lambda current: enqueue_broadcast(
        current,
        admin_id=query.from_user.id,
        segment=f"public_discount:{code}",
        recipients=recipients,
        message=message,
    ))
    with_db(lambda current: audit(current, query.from_user.id, "public_discount_broadcast", f"{code}:{job['id']}:{len(recipients)}"))
    await edit(query, f"✅ ارسال کد در صف قرار گرفت.\nشناسه صف: <code>{job['id']}</code>\nگیرندگان: <b>{len(recipients)}</b>", [[InlineKeyboardButton("📣 مشاهده صف ارسال", callback_data="broadcast_queue_panel"), InlineKeyboardButton("↩️ کد", callback_data=f"public_discount_view:{code}")]])


async def a_crm_segments(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_CRM):
        return
    query = update.callback_query
    await query.answer()
    snapshot = with_db(crm_segment_snapshot)
    ordered = sorted(snapshot.items(), key=lambda item: (-len(item[1]), SEGMENT_LABELS.get(item[0], item[0])))
    lines = ["🧩 <b>تقسیم خودکار مشتریان در CRM</b>", "", "گروه‌ها از خرید، فعالیت، وضعیت VIP، قیف فروش و استفاده از تخفیف ساخته می‌شوند.", ""]
    rows: list[list[InlineKeyboardButton]] = []
    for code, members in ordered[:24]:
        label = SEGMENT_LABELS.get(code, code)
        lines.append(f"• {esc(label)}: <b>{len(members)}</b>")
        rows.append([InlineKeyboardButton(f"{label} · {len(members)}", callback_data=f"crm_segment:{code}:0")])
    if not ordered:
        lines.append("هنوز اطلاعات کافی برای گروه‌بندی وجود ندارد.")
    rows.append([InlineKeyboardButton("↩️ کاربران و CRM", callback_data="admin_cat:users")])
    await edit(query, "\n".join(lines)[:3900], rows)


async def crm_segment_members(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_CRM):
        return
    query = update.callback_query
    await query.answer()
    _, code, page_text = str(query.data).split(":", 2)
    page = max(0, int(page_text))
    members = with_db(crm_segment_snapshot).get(code, [])
    page_size = 10
    total_pages = max(1, (len(members) + page_size - 1) // page_size)
    page = min(page, total_pages - 1)
    selected = members[page * page_size:(page + 1) * page_size]
    db = load_db()
    rows: list[list[InlineKeyboardButton]] = []
    for uid in selected:
        user = db.get("users", {}).get(uid, {})
        name = str(user.get("first_name") or user.get("username") or uid)
        rows.append([InlineKeyboardButton(f"👤 {name} · {uid}"[:62], callback_data=f"crm_open:{uid}")])
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton("◀️ قبلی", callback_data=f"crm_segment:{code}:{page - 1}"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton("بعدی ▶️", callback_data=f"crm_segment:{code}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton("↩️ گروه‌های CRM", callback_data="a_crm_segments")])
    await edit(query, f"🧩 <b>{esc(SEGMENT_LABELS.get(code, code))}</b>\n\nتعداد: <b>{len(members)}</b>\nصفحه {page + 1} از {total_pages}", rows)


# ───────────────────────────── Admin VIP settings ─────────────────────────────
async def a_vip_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_VIP_SETTINGS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    snapshot = load_db()
    settings = snapshot.get("vip_settings", {})
    usdt_enabled = bool(settings.get("usdt_enabled", False))
    if not usdt_enabled:
        usdt_status = "غیرفعال ⛔"
    elif usdt_payment_settings_ready(snapshot):
        usdt_status = "فعال و آماده ✅"
    else:
        usdt_status = "فعال اما ناقص ⚠️"
    rows = [
        [InlineKeyboardButton("🧩 مدیریت پلن‌های فروش", callback_data="a_vip_plans")],
        [InlineKeyboardButton("💰 قیمت پیش‌فرض قدیمی", callback_data="vip_field:price")],
        [InlineKeyboardButton("💳 تغییر شماره کارت", callback_data="vip_field:card_number")],
        [InlineKeyboardButton("👤 تغییر نام صاحب کارت", callback_data="vip_field:owner_name")],
        [InlineKeyboardButton(f"₮ پرداخت تتر: {usdt_status}", callback_data="vip_usdt_toggle")],
        [
            InlineKeyboardButton("👛 آدرس کیف پول تتر", callback_data="vip_field:usdt_wallet_address"),
            InlineKeyboardButton("🌐 شبکه تتر", callback_data="vip_field:usdt_network"),
        ],
        [InlineKeyboardButton("💱 نرخ هر USDT به تومان", callback_data="vip_field:usdt_rate_toman")],
        [InlineKeyboardButton("🗓 مدت پیش‌فرض قدیمی", callback_data="vip_field:duration_days")],
        [InlineKeyboardButton("↩️ فروش و اشتراک", callback_data="admin_cat:sales")],
    ]
    await edit(
        query,
        "💳 <b>تنظیمات VIP و روش‌های پرداخت</b>\n\n"
        f"💰 قیمت: <b>{int(settings.get('price', 0)):,}</b> تومان\n"
        f"💳 کارت: <code>{esc(settings.get('card_number') or '—')}</code>\n"
        f"👤 نام: <b>{esc(settings.get('owner_name') or '—')}</b>\n"
        f"🗓 مدت پیش‌فرض: <b>{int(settings.get('duration_days', 30))} روز</b>\n\n"
        f"₮ پرداخت تتر: <b>{usdt_status}</b>\n"
        f"🌐 شبکه: <b>{esc(settings.get('usdt_network') or 'TRC20')}</b>\n"
        f"👛 کیف پول: <code>{esc(settings.get('usdt_wallet_address') or '—')}</code>\n"
        f"💱 نرخ هر تتر: <b>{float(settings.get('usdt_rate_toman', 0) or 0):,.0f} تومان</b>\n\n"
        "پس از تأیید فیش کارت یا تتر، همان فرایند استاندارد فعال‌سازی VIP اجرا می‌شود: لینک ورود یک‌بارمصرف ساخته می‌شود و کاربر در پایان مدت پلن از کانال خصوصی حذف خواهد شد.",
        rows,
    )
    return VIP_FIELD_VALUE


async def vip_usdt_toggle_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_VIP_SETTINGS):
        return ConversationHandler.END
    query = update.callback_query

    def mutate(db: dict[str, Any]) -> bool:
        settings = db.setdefault("vip_settings", {})
        enabled = not bool(settings.get("usdt_enabled", False))
        settings["usdt_enabled"] = enabled
        audit(db, query.from_user.id, "vip_usdt_toggle", "enabled" if enabled else "disabled")
        return enabled

    with_db(mutate)
    return await a_vip_settings(update, context)


async def vip_field_select(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_VIP_SETTINGS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    field = query.data.split(":", 1)[1]
    allowed = {"price", "card_number", "owner_name", "duration_days", "usdt_wallet_address", "usdt_network", "usdt_rate_toman"}
    if field not in allowed:
        await query.answer("فیلد نامعتبر است.", show_alert=True)
        return ConversationHandler.END
    context.user_data["vip_field"] = field
    prompts = {
        "price": "💰 قیمت جدید را به تومان وارد کنید:",
        "card_number": "💳 شماره کارت جدید را وارد کنید:",
        "owner_name": "👤 نام صاحب کارت را وارد کنید:",
        "duration_days": "🗓 تعداد روز اشتراک را وارد کنید:",
        "usdt_wallet_address": "👛 آدرس کیف پول تتر را دقیق وارد کنید:",
        "usdt_network": "🌐 نام شبکه تتر را وارد کنید؛ مثال: TRC20 یا BEP20:",
        "usdt_rate_toman": "💱 قیمت هر ۱ تتر را به تومان وارد کنید؛ مثال: 95000:",
    }
    await edit(query, prompts[field], back("a_vip_settings"))
    return VIP_FIELD_VALUE


async def vip_field_value(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_VIP_SETTINGS):
        return ConversationHandler.END
    field = context.user_data.get("vip_field")
    raw = (update.message.text or "").strip()
    allowed = {"price", "card_number", "owner_name", "duration_days", "usdt_wallet_address", "usdt_network", "usdt_rate_toman"}
    if field not in allowed:
        await reply(update, "❌ ابتدا یک فیلد را از پنل انتخاب کنید.")
        return ConversationHandler.END
    try:
        if field == "price":
            value: Any = parse_positive_int(_ascii_digits(raw), maximum=10_000_000_000)
        elif field == "duration_days":
            value = parse_positive_int(_ascii_digits(raw), maximum=3650)
        elif field == "card_number":
            value = _normalize_card_number(raw)
        elif field == "usdt_rate_toman":
            value = parse_positive_int(_ascii_digits(raw.replace(",", "")), maximum=10_000_000_000)
        elif field == "usdt_wallet_address":
            if not 10 <= len(raw) <= 160 or any(char.isspace() or ord(char) < 33 for char in raw):
                raise ValueError("آدرس کیف پول باید بین ۱۰ تا ۱۶۰ کاراکتر و بدون فاصله باشد.")
            value = raw
        elif field == "usdt_network":
            value = raw.upper()
            if not 2 <= len(value) <= 32 or any(ord(char) < 33 for char in value):
                raise ValueError("نام شبکه باید بین ۲ تا ۳۲ کاراکتر معتبر باشد.")
        else:
            if not 2 <= len(raw) <= 60 or any(ord(char) < 32 for char in raw):
                raise ValueError("نام صاحب کارت باید بین ۲ تا ۶۰ کاراکتر معتبر باشد.")
            value = raw
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return VIP_FIELD_VALUE

    def mutate(db: dict) -> None:
        db.setdefault("vip_settings", {})[field] = value
        safe_detail = f"{field}=updated" if field in {"card_number", "owner_name", "usdt_wallet_address"} else f"{field}={value}"
        audit(db, update.effective_user.id, "vip_setting", safe_detail)

    with_db(mutate)
    context.user_data.pop("vip_field", None)
    await reply(update, "✅ تنظیمات ذخیره شد.", [[InlineKeyboardButton("🔙 تنظیمات VIP", callback_data="a_vip_settings")]])
    return ConversationHandler.END


# ───────────────────────────── Admin discounts ────────────────────────────────
def _discount_stock_text(db: dict[str, Any]) -> str:
    stock = discount_stock_snapshot(db)
    return " | ".join(f"{tier}٪: {stock[tier]}" for tier in DISCOUNT_TIERS)


async def a_disc(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_DISCOUNTS):
        return
    query = update.callback_query
    await query.answer()
    with_db(ensure_discount_system)
    db = load_db()
    rows = [
        [InlineKeyboardButton("🌐 کدهای عمومی زمان‌دار", callback_data="a_public_discounts")],
        [InlineKeyboardButton("📦 شارژ موجودی کدهای اختصاصی", callback_data="disc_create")],
        [InlineKeyboardButton("📤 ارسال کد اختصاصی به کاربر", callback_data="disc_send")],
        [InlineKeyboardButton("🎲 ارسال رندوم به چند کاربر", callback_data="disc_random")],
        [InlineKeyboardButton("📋 موجودی و آخرین کدها", callback_data="disc_list")],
        [InlineKeyboardButton("↩️ فروش و اشتراک", callback_data="admin_cat:sales")],
    ]
    await edit(
        query,
        "🎟 <b>مدیریت کدهای تخفیف</b>\n\n"
        "پنج دسته ثابت فعال هستند: ۱۰، ۲۰، ۳۰، ۴۰ و ۵۰ درصد.\n"
        f"📦 موجودی فعلی: <code>{_discount_stock_text(db)}</code>",
        rows,
    )
    return ConversationHandler.END


async def disc_create_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_DISCOUNTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    stock = discount_stock_snapshot(load_db())
    rows = [
        [InlineKeyboardButton(f"{tier}٪ — موجودی {stock[tier]}", callback_data=f"disc_percent:{tier}")]
        for tier in DISCOUNT_TIERS
    ]
    rows.append(back("a_disc")[0])
    await edit(query, "دسته را انتخاب کنید. پس از تأیید، ۵ کد جدید به موجودی آن دسته اضافه می‌شود:", rows)
    return DISC_PERCENT


async def disc_percent_select(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_DISCOUNTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    percent = int(query.data.split(":", 1)[1])
    rows = [
        [InlineKeyboardButton("✅ تأیید و ساخت ۵ کد", callback_data=f"disc_refill_do:{percent}")],
        [InlineKeyboardButton("❌ انصراف", callback_data="a_disc")],
    ]
    await edit(query, f"۵ کد جدید برای دسته <b>{percent}٪</b> ساخته شود؟", rows)
    return DISC_PERCENT


async def disc_refill_do(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_DISCOUNTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    percent = int(query.data.split(":", 1)[1])

    def refill(db: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[int, int]]:
        created = refill_discount_pool(db, percent, count=5)
        audit(db, query.from_user.id, "discount_pool_refill", f"{percent}% x5")
        return created, discount_stock_snapshot(db)

    created, stock = with_db(refill)
    codes = "\n".join(f"<code>{esc(item['code'])}</code>" for item in created)
    await edit(
        query,
        f"✅ پنج کد {percent}٪ ساخته شد.\n\n{codes}\n\n📦 موجودی جدید: <b>{stock[percent]}</b>",
        back("a_disc"),
    )
    return ConversationHandler.END


async def disc_send_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_DISCOUNTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    await edit(
        query,
        "👤 آیدی عددی یا نام کاربری کاربر را بفرستید.\n\n"
        "نمونه: <code>123456789</code> یا <code>@username</code>\n"
        "برای ارسال با نام کاربری، کاربر باید حداقل یک‌بار ربات را Start کرده باشد.",
        back("a_disc"),
    )
    return DISC_SEND_UID


async def disc_send_uid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_DISCOUNTS):
        return ConversationHandler.END
    try:
        uid = resolve_registered_user_id(load_db(), update.effective_message.text)
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return DISC_SEND_UID
    context.user_data["disc_target_uid"] = uid
    stock = discount_stock_snapshot(load_db())
    rows = [
        [InlineKeyboardButton(f"{tier}٪ — موجودی {stock[tier]}", callback_data=f"disc_send_percent:{tier}")]
        for tier in DISCOUNT_TIERS
    ]
    rows.append(back("a_disc")[0])
    await reply(update, f"کاربر <code>{uid}</code> انتخاب شد. درصد را انتخاب کنید:", rows)
    return DISC_SEND_PERCENT


async def disc_send_percent(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_DISCOUNTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    uid = context.user_data.get("disc_target_uid")
    if not uid:
        await query.answer("شناسه کاربر موجود نیست؛ دوباره شروع کنید.", show_alert=True)
        return ConversationHandler.END
    percent = int(query.data.split(":", 1)[1])

    def assign(db: dict[str, Any]) -> tuple[dict[str, Any], bool, int]:
        item, auto_created = assign_discount_from_pool(
            db,
            percent,
            uid,
            issued_via=f"admin:{query.from_user.id}",
            allow_auto_create=True,
        )
        remaining = discount_stock_snapshot(db)[percent]
        record_user_reward(
            db,
            uid,
            f"کد تخفیف {percent}٪",
            reward_type="discount",
            detail=item["code"],
            source="admin_discount",
            status="delivered",
            reference_id=item["code"],
        )
        audit(db, query.from_user.id, "send_discount", f"{item['code']}->{uid}")
        return item, auto_created, remaining

    item, auto_created, remaining = with_db(assign)
    try:
        await _telegram_request_with_button_fallback(context.bot.send_message, 
            uid,
            f"🎟 کد تخفیف اختصاصی <b>{percent}٪</b> شما:\n<code>{item['code']}</code>\n"
            f"مهلت: {display_dt(item['expires_at'])}",
            parse_mode=ParseMode.HTML,
        )
    except TelegramError:
        logger.exception("Could not send discount to user %s", uid)
        with_db(lambda db: (return_discount_to_pool(db, item["code"], uid), update_reward_status(db, item["code"], "cancelled")))
        await edit(
            query,
            "⚠️ ارسال تلگرام ناموفق بود و کد دوباره به موجودی برگشت. "
            "کاربر باید ابتدا ربات را Start کند.",
            back("a_disc"),
        )
        return ConversationHandler.END
    source_note = "\nℹ️ موجودی خالی بود و ربات یک کد جدید ساخت." if auto_created else ""
    await edit(
        query,
        f"✅ کد <code>{item['code']}</code> برای کاربر <code>{uid}</code> ارسال شد.\n"
        f"📦 موجودی باقی‌مانده دسته {percent}٪: <b>{remaining}</b>{source_note}",
        back("a_disc"),
    )
    context.user_data.pop("disc_target_uid", None)
    return ConversationHandler.END



async def disc_random_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_DISCOUNTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    stock = discount_stock_snapshot(load_db())
    rows = [[InlineKeyboardButton(f"{tier}٪ — موجودی {stock[tier]}", callback_data=f"disc_random_percent:{tier}")] for tier in DISCOUNT_TIERS]
    rows.append(back("a_disc")[0])
    await edit(query, "🎲 دسته تخفیف برای ارسال تصادفی را انتخاب کنید:", rows)
    return DISC_RANDOM_PERCENT


async def disc_random_percent(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_DISCOUNTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    context.user_data["disc_random_percent"] = int(query.data.split(":", 1)[1])
    eligible = len(random_reward_recipients(load_db(), 10_000))
    await edit(query, f"تعداد برندگان را وارد کنید. کاربران واجد شرایط: <b>{eligible}</b>\nحداکثر ۱۰۰ نفر.", back("a_disc"))
    return DISC_RANDOM_COUNT


async def disc_random_count(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_DISCOUNTS):
        return ConversationHandler.END
    try:
        count = int((update.effective_message.text or "").strip())
        if not 1 <= count <= 100:
            raise ValueError("تعداد باید بین ۱ تا ۱۰۰ باشد")
        percent = int(context.user_data["disc_random_percent"])
    except (ValueError, KeyError) as exc:
        await reply(update, f"❌ {esc(exc)}")
        return DISC_RANDOM_COUNT
    recipients = random_reward_recipients(load_db(), count)
    if not recipients:
        await reply(update, "❌ کاربر واجد شرایطی وجود ندارد.", back("a_disc"))
        return ConversationHandler.END
    sent: list[int] = []
    failed: list[int] = []
    for uid in recipients:
        def assign(db: dict[str, Any], user_id: int = uid):
            item, _ = assign_discount_from_pool(db, percent, user_id, issued_via=f"random:{update.effective_user.id}", allow_auto_create=True)
            record_user_reward(
                db,
                user_id,
                f"کد تخفیف تصادفی {percent}٪",
                reward_type="discount",
                detail=item["code"],
                source="admin_random_discount",
                status="delivered",
                reference_id=item["code"],
            )
            return item
        item = with_db(assign)
        try:
            await _telegram_request_with_button_fallback(context.bot.send_message, 
                uid,
                f"🎉 شما به‌صورت تصادفی برنده کد تخفیف <b>{percent}٪</b> شدید!\n<code>{item['code']}</code>\nمهلت: {display_dt(item['expires_at'])}",
                parse_mode=ParseMode.HTML,
            )
            sent.append(uid)
        except TelegramError:
            failed.append(uid)
            with_db(lambda db, code=item["code"], user_id=uid: (return_discount_to_pool(db, code, user_id), update_reward_status(db, code, "cancelled")))
        await asyncio.sleep(0.05)
    with_db(lambda db: audit(db, update.effective_user.id, "random_discount", f"{percent}%:{len(sent)}/{len(failed)}"))
    context.user_data.pop("disc_random_percent", None)
    await reply(
        update,
        f"✅ قرعه‌کشی کد تخفیف تمام شد.\nارسال موفق: <b>{len(sent)}</b>\nارسال ناموفق: <b>{len(failed)}</b>",
        back("a_disc"),
    )
    return ConversationHandler.END


async def disc_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_DISCOUNTS):
        return
    query = update.callback_query
    await query.answer()
    db = load_db()
    codes = list(db.get("discount_codes", {}).values())
    codes.sort(key=lambda item: item.get("created_at", ""), reverse=True)
    lines = [
        "📋 <b>موجودی کدهای تخفیف</b>",
        f"<code>{_discount_stock_text(db)}</code>",
        "",
        "<b>آخرین کدها</b>",
    ]
    for item in codes[:30]:
        lines.append(
            f"• <code>{esc(item.get('code'))}</code> | {int(item.get('percent', 0))}٪ | "
            f"{esc(item.get('status'))} | کاربر: <code>{esc(item.get('assigned_to') or 'موجودی')}</code>"
        )
    if not codes:
        lines.append("کدی وجود ندارد.")
    await edit(query, "\n".join(lines), back("a_disc"))


# ───────────────────────────── Admin education ────────────────────────────────
async def a_edu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_EDUCATION):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    stats = education_statistics(load_db())
    rows = [
        [InlineKeyboardButton("➕ افزودن درس", callback_data="lesson_add")],
        [InlineKeyboardButton("📋 مدیریت همه درس‌ها", callback_data="lesson_list")],
        [InlineKeyboardButton("🧭 تنظیمات آموزش", callback_data="ecc_mod:edu")],
        back("admin_home")[0],
    ]
    await edit(
        query,
        "📚 <b>مدیریت کامل آموزش</b>\n\n"
        f"کل: <b>{stats['total']}</b> | منتشرشده: <b>{stats['published']}</b> | "
        f"پیش‌نویس: <b>{stats['drafts']}</b> | آرشیو: <b>{stats['archived']}</b>\n"
        f"بازدید: <b>{stats['views']}</b> | تکمیل درس: <b>{stats['completions']}</b>",
        rows,
    )
    return ConversationHandler.END


async def lesson_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_EDUCATION):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    await edit(
        query,
        "درس را در یک پیام با قالب زیر ارسال کنید:\n"
        "<code>دسته | دوره | فصل | عنوان | free/paid | قیمت | مدت‌دقیقه | draft/published | متن درس</code>\n\n"
        "نمونه:\n"
        "<code>مقدماتی | مدیریت ریسک | فصل ۱ | ریسک چیست؟ | free | 0 | 8 | published | متن کامل</code>",
        back("a_edu"),
    )
    return LESSON_INPUT


async def lesson_add_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_EDUCATION):
        return ConversationHandler.END
    parts = [part.strip() for part in (update.message.text or "").split("|", 8)]
    if len(parts) != 9:
        await reply(update, "❌ قالب باید دقیقاً ۹ بخش داشته باشد.")
        return LESSON_INPUT
    category, course, chapter, title, access_type, price_raw, duration_raw, status, text = parts
    try:
        price = int(price_raw.replace(",", ""))
        duration = int(duration_raw)
        lesson = with_db(
            lambda db: create_education_lesson(
                db,
                category=category,
                course=course,
                chapter=chapter,
                title=title,
                access_type=access_type,
                price=price,
                duration_minutes=duration,
                status=status.lower(),
                text=text,
                actor_id=update.effective_user.id,
            )
        )
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return LESSON_INPUT
    with_db(lambda db: audit(db, update.effective_user.id, "lesson_add", str(lesson["id"])))
    await reply(
        update,
        f"✅ درس <b>{esc(lesson['title'])}</b> با وضعیت <b>{esc(lesson['status'])}</b> ثبت شد.",
        back(f"lesson_manage:{lesson['id']}"),
    )
    return ConversationHandler.END


async def lesson_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_EDUCATION):
        return
    query = update.callback_query
    await query.answer()
    lessons = [item for item in load_db().get("lessons", []) if isinstance(item, dict)]
    lessons.sort(key=lambda item: int(item.get("id", 0) or 0), reverse=True)
    if not lessons:
        await edit(query, "درسی ثبت نشده است.", back("a_edu"))
        return
    rows = [
        [InlineKeyboardButton(
            f"{'✅' if item.get('status', 'published') == 'published' else '📝' if item.get('status') == 'draft' else '📦'} "
            f"#{item['id']} | {str(item.get('title'))[:34]}",
            callback_data=f"lesson_manage:{item['id']}",
        )]
        for item in lessons[:80]
    ]
    rows += back("a_edu")
    await edit(query, "📋 <b>مدیریت درس‌ها</b>\nبرای مشاهده ابزارهای کامل، درس را انتخاب کنید:", rows)


async def lesson_manage(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_EDUCATION):
        return
    query = update.callback_query
    lesson_id = query.data.split(":", 1)[1]
    lesson = find_education_lesson(load_db(), lesson_id)
    if not lesson:
        await query.answer("درس پیدا نشد", show_alert=True)
        return
    await query.answer()
    rating_count = int(lesson.get("rating_count", 0) or 0)
    average = float(lesson.get("rating_total", 0) or 0) / rating_count if rating_count else 0
    rows = [
        [
            InlineKeyboardButton("✏️ ویرایش", callback_data=f"lesson_edit:{lesson['id']}"),
            InlineKeyboardButton("📄 کپی", callback_data=f"lesson_duplicate:{lesson['id']}"),
        ],
        [
            InlineKeyboardButton("✅ انتشار", callback_data=f"lesson_status:{lesson['id']}:published"),
            InlineKeyboardButton("📝 پیش‌نویس", callback_data=f"lesson_status:{lesson['id']}:draft"),
            InlineKeyboardButton("📦 آرشیو", callback_data=f"lesson_status:{lesson['id']}:archived"),
        ],
        [InlineKeyboardButton("🗑 حذف دائمی", callback_data=f"lesson_delete:{lesson['id']}")],
        *back("lesson_list"),
    ]
    await edit(
        query,
        f"📖 <b>درس #{lesson['id']}</b>\n\n"
        f"عنوان: <b>{esc(lesson.get('title'))}</b>\n"
        f"دوره: {esc(lesson.get('course'))} | فصل: {esc(lesson.get('chapter'))}\n"
        f"دسته: {esc(lesson.get('category'))}\n"
        f"نوع: <b>{esc(lesson.get('access_type'))}</b> | قیمت: <b>{int(lesson.get('price', 0) or 0):,}</b>\n"
        f"وضعیت: <b>{esc(lesson.get('status'))}</b> | مدت: <b>{int(lesson.get('duration_minutes', 5) or 5)} دقیقه</b>\n"
        f"بازدید: <b>{int(lesson.get('views', 0) or 0)}</b> | امتیاز: <b>{average:.1f}</b> ({rating_count})\n\n"
        f"{esc(str(lesson.get('text') or '')[:1000])}",
        rows,
    )


async def lesson_edit_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_EDUCATION):
        return ConversationHandler.END
    query = update.callback_query
    lesson_id = query.data.split(":", 1)[1]
    lesson = find_education_lesson(load_db(), lesson_id)
    if not lesson:
        await query.answer("درس پیدا نشد", show_alert=True)
        return ConversationHandler.END
    context.user_data["lesson_edit_id"] = int(lesson_id)
    await query.answer()
    await edit(
        query,
        "نسخه جدید درس را با قالب زیر ارسال کنید:\n"
        "<code>دسته | دوره | فصل | عنوان | free/paid | قیمت | مدت‌دقیقه | متن</code>",
        back(f"lesson_manage:{lesson_id}"),
    )
    return LESSON_EDIT_INPUT


async def lesson_edit_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_EDUCATION):
        return ConversationHandler.END
    lesson_id = context.user_data.get("lesson_edit_id")
    parts = [part.strip() for part in str(update.effective_message.text or "").split("|", 7)]
    if len(parts) != 8:
        await reply(update, "❌ قالب باید دقیقاً ۸ بخش داشته باشد.")
        return LESSON_EDIT_INPUT
    category, course, chapter, title, access_type, price, duration, text = parts
    try:
        lesson = with_db(
            lambda db: update_education_lesson(
                db,
                lesson_id,
                category=category,
                course=course,
                chapter=chapter,
                title=title,
                access_type=access_type,
                price=int(price.replace(",", "")),
                duration_minutes=int(duration),
                text=text,
            )
        )
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return LESSON_EDIT_INPUT
    context.user_data.pop("lesson_edit_id", None)
    with_db(lambda db: audit(db, update.effective_user.id, "lesson_edit", str(lesson["id"])))
    await reply(update, f"✅ درس #{lesson['id']} ویرایش شد.", back(f"lesson_manage:{lesson['id']}"))
    return ConversationHandler.END


async def lesson_status_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_EDUCATION):
        return
    query = update.callback_query
    _, lesson_id, status = query.data.split(":", 2)
    try:
        lesson = with_db(lambda db: set_lesson_status(db, lesson_id, status))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    with_db(lambda db: audit(db, query.from_user.id, "lesson_status", f"{lesson_id}:{status}"))
    await query.answer("وضعیت درس تغییر کرد", show_alert=True)
    rows = [[InlineKeyboardButton("🔙 بازگشت به درس", callback_data=f"lesson_manage:{lesson['id']}")]]
    await edit(query, f"✅ وضعیت درس #{lesson['id']} به <b>{esc(status)}</b> تغییر کرد.", rows)


async def lesson_duplicate_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_EDUCATION):
        return
    query = update.callback_query
    lesson_id = query.data.split(":", 1)[1]
    try:
        lesson = with_db(lambda db: duplicate_lesson(db, lesson_id, query.from_user.id))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    with_db(lambda db: audit(db, query.from_user.id, "lesson_duplicate", f"{lesson_id}->{lesson['id']}"))
    await query.answer("کپی به‌صورت پیش‌نویس ساخته شد", show_alert=True)
    await edit(
        query,
        f"✅ کپی درس با شناسه <b>#{lesson['id']}</b> ساخته شد.",
        back(f"lesson_manage:{lesson['id']}"),
    )


async def lesson_delete(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_EDUCATION):
        return
    query = update.callback_query
    lesson_id = query.data.split(":", 1)[1]
    lesson = with_db(lambda db: delete_education_lesson(db, lesson_id))
    if not lesson:
        await query.answer("درس پیدا نشد", show_alert=True)
        return
    with_db(lambda db: audit(db, query.from_user.id, "lesson_delete", str(lesson_id)))
    await query.answer("درس حذف شد", show_alert=True)
    await edit(query, f"✅ درس <b>{esc(lesson.get('title'))}</b> حذف شد.", back("lesson_list"))

# ───────────────────────────── Admin missions ─────────────────────────────────
async def a_missions(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_MISSIONS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    missions = [item for item in load_db().get("missions", []) if isinstance(item, dict)]
    active_count = sum(bool(item.get("active", True)) for item in missions)
    rows = [
        [InlineKeyboardButton("➕ افزودن مأموریت", callback_data="mission_add")],
        [InlineKeyboardButton("🎁 تکمیل دستی برای کاربر", callback_data="mission_manual")],
        [InlineKeyboardButton("🧭 تنظیمات مأموریت", callback_data="ecc_mod:missions")],
    ]
    rows.extend([
        [InlineKeyboardButton(
            f"{'✅' if item.get('active', True) else '⛔️'} #{item.get('id')} — {str(item.get('title'))[:32]}",
            callback_data=f"mission_manage:{item.get('id')}",
        )]
        for item in sorted(missions, key=lambda row: int(row.get("id", 0) or 0), reverse=True)[:60]
    ])
    rows += back("admin_home")
    await edit(
        query,
        "✅ <b>مدیریت کامل مأموریت‌ها</b>\n\n"
        f"کل: <b>{len(missions)}</b> | فعال: <b>{active_count}</b> | غیرفعال: <b>{len(missions)-active_count}</b>\n"
        "رویداد، هدف، دوره تکرار، بازه زمانی و پاداش از داخل هر مأموریت قابل مدیریت است.",
        rows,
    )
    return ConversationHandler.END


async def mission_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_MISSIONS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    events = "، ".join(sorted(MISSION_EVENTS))
    await edit(
        query,
        "مأموریت را با قالب زیر ارسال کنید:\n"
        "<code>عنوان | امتیاز | event | target | period | active | start | end | random_bonus | توضیح</code>\n\n"
        "period: <code>one_time/daily/weekly/monthly</code>\n"
        "active: <code>on/off</code>\n"
        "start/end: زمان ISO یا <code>-</code>\n"
        f"eventها: <code>{esc(events)}</code>",
        back("a_missions"),
    )
    return MISSION_INPUT


def _parse_mission_payload(raw: str) -> dict[str, Any]:
    parts = [part.strip() for part in raw.split("|", 9)]
    if len(parts) != 10:
        raise ValueError("قالب باید دقیقاً ۱۰ بخش داشته باشد")
    title, reward_raw, event, target_raw, period, active_raw, start, end, bonus_raw, description = parts
    active_text = active_raw.casefold()
    if active_text not in {"on", "off", "true", "false", "1", "0", "فعال", "غیرفعال"}:
        raise ValueError("active باید on یا off باشد")
    return {
        "title": title,
        "reward": int(reward_raw.replace(",", "")),
        "event": event,
        "target": int(target_raw),
        "period": period,
        "active": active_text in {"on", "true", "1", "فعال"},
        "starts_at": None if start in {"", "-"} else start,
        "ends_at": None if end in {"", "-"} else end,
        "random_bonus_max": int(bonus_raw.replace(",", "")),
        "description": description,
    }


async def mission_add_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_MISSIONS):
        return ConversationHandler.END
    try:
        payload = _parse_mission_payload(str(update.message.text or ""))
        item = with_db(
            lambda db: create_managed_mission(
                db,
                **payload,
                actor_id=update.effective_user.id,
            )
        )
    except (ValueError, TypeError) as exc:
        await reply(update, f"❌ {esc(exc)}")
        return MISSION_INPUT
    with_db(lambda db: audit(db, update.effective_user.id, "mission_add", str(item["id"])))
    await reply(update, f"✅ مأموریت #{item['id']} ثبت شد.", back(f"mission_manage:{item['id']}"))
    return ConversationHandler.END


async def mission_manage(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MISSIONS):
        return
    query = update.callback_query
    mission_id = query.data.split(":", 1)[1]
    item = find_mission(load_db(), mission_id)
    if not item:
        await query.answer("مأموریت پیدا نشد", show_alert=True)
        return
    await query.answer()
    rows = [
        [
            InlineKeyboardButton("✏️ ویرایش", callback_data=f"mission_edit:{item['id']}"),
            InlineKeyboardButton("📄 کپی", callback_data=f"mission_duplicate:{item['id']}"),
        ],
        [InlineKeyboardButton(
            "⛔️ غیرفعال" if item.get("active", True) else "✅ فعال",
            callback_data=f"mission_toggle:{item['id']}",
        )],
        [InlineKeyboardButton("🗑 حذف", callback_data=f"mission_delete:{item['id']}")],
        *back("a_missions"),
    ]
    await edit(
        query,
        f"✅ <b>مأموریت #{item['id']}</b>\n\n"
        f"عنوان: <b>{esc(item.get('title'))}</b>\n"
        f"event: <code>{esc(item.get('event'))}</code>\n"
        f"هدف: <b>{int(item.get('target', 1) or 1)}</b> | دوره: <b>{esc(item.get('period'))}</b>\n"
        f"پاداش: <b>{int(item.get('reward', 0) or 0)}</b> | جایزه تصادفی تا: <b>{int(item.get('random_bonus_max', 0) or 0)}</b>\n"
        f"وضعیت: <b>{'فعال' if item.get('active', True) else 'غیرفعال'}</b>\n"
        f"شروع: <code>{esc(item.get('starts_at') or 'بدون محدودیت')}</code>\n"
        f"پایان: <code>{esc(item.get('ends_at') or 'بدون محدودیت')}</code>\n\n"
        f"{esc(item.get('description') or 'بدون توضیح')}",
        rows,
    )


async def mission_edit_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_MISSIONS):
        return ConversationHandler.END
    query = update.callback_query
    mission_id = query.data.split(":", 1)[1]
    if not find_mission(load_db(), mission_id):
        await query.answer("مأموریت پیدا نشد", show_alert=True)
        return ConversationHandler.END
    context.user_data["mission_edit_id"] = int(mission_id)
    await query.answer()
    await edit(
        query,
        "اطلاعات کامل جدید را با همان قالب ۱۰ بخشی ارسال کنید:\n"
        "<code>عنوان | امتیاز | event | target | period | active | start | end | random_bonus | توضیح</code>",
        back(f"mission_manage:{mission_id}"),
    )
    return MISSION_EDIT_INPUT


async def mission_edit_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_MISSIONS):
        return ConversationHandler.END
    mission_id = context.user_data.get("mission_edit_id")
    try:
        payload = _parse_mission_payload(str(update.effective_message.text or ""))
        item = with_db(lambda db: update_managed_mission(db, mission_id, **payload))
    except (ValueError, TypeError) as exc:
        await reply(update, f"❌ {esc(exc)}")
        return MISSION_EDIT_INPUT
    context.user_data.pop("mission_edit_id", None)
    with_db(lambda db: audit(db, update.effective_user.id, "mission_edit", str(item["id"])))
    await reply(update, f"✅ مأموریت #{item['id']} ویرایش شد.", back(f"mission_manage:{item['id']}"))
    return ConversationHandler.END


async def mission_toggle_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MISSIONS):
        return
    query = update.callback_query
    mission_id = query.data.split(":", 1)[1]
    try:
        item = with_db(lambda db: toggle_mission(db, mission_id))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    with_db(lambda db: audit(db, query.from_user.id, "mission_toggle", f"{mission_id}:{item.get('active')}"))
    await query.answer("فعال شد" if item.get("active") else "غیرفعال شد", show_alert=True)
    await edit(
        query,
        f"✅ وضعیت مأموریت #{item['id']} به <b>{'فعال' if item.get('active') else 'غیرفعال'}</b> تغییر کرد.",
        back(f"mission_manage:{item['id']}"),
    )


async def mission_duplicate_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MISSIONS):
        return
    query = update.callback_query
    mission_id = query.data.split(":", 1)[1]
    try:
        item = with_db(lambda db: duplicate_mission(db, mission_id, query.from_user.id))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    with_db(lambda db: audit(db, query.from_user.id, "mission_duplicate", f"{mission_id}->{item['id']}"))
    await query.answer("کپی غیرفعال ساخته شد", show_alert=True)
    await edit(query, f"✅ مأموریت کپی با شناسه #{item['id']} ساخته شد.", back(f"mission_manage:{item['id']}"))


async def mission_manual_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_MISSIONS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    await edit(query, "شناسه عددی کاربر را وارد کنید:", back("a_missions"))
    return MISSION_MANUAL_UID


async def mission_manual_uid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_MISSIONS):
        return ConversationHandler.END
    try:
        uid = parse_positive_int(update.message.text)
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return MISSION_MANUAL_UID
    context.user_data["mission_manual_uid"] = uid
    manual = [
        item for item in load_db().get("missions", [])
        if isinstance(item, dict) and item.get("event") == "manual" and mission_available(item)
    ]
    if not manual:
        await reply(update, "❌ مأموریت دستی فعالی ثبت نشده است.", back("a_missions"))
        return ConversationHandler.END
    rows = [[InlineKeyboardButton(f"#{item['id']} | {item['title']}", callback_data=f"mission_manual_id:{item['id']}")] for item in manual[:40]]
    rows += back("a_missions")
    await reply(update, "مأموریت دستی را انتخاب کنید:", rows)
    return MISSION_MANUAL_ID


async def mission_manual_complete(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_MISSIONS):
        return ConversationHandler.END
    query = update.callback_query
    uid = context.user_data.get("mission_manual_uid")
    try:
        mission_id = int(query.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await query.answer("مأموریت نامعتبر است.", show_alert=True)
        return ConversationHandler.END

    def complete(db: dict[str, Any]) -> tuple[dict[str, Any] | None, bool]:
        mission = find_mission(db, mission_id)
        if not mission or mission.get("event") != "manual":
            return None, False
        changed = complete_mission(db, uid, mission)
        if changed:
            audit(db, query.from_user.id, "mission_manual_complete", f"{uid}/{mission_id}")
        return dict(mission), changed

    mission, changed = with_db(complete)
    if not mission:
        await query.answer("مأموریت پیدا نشد.", show_alert=True)
        return ConversationHandler.END
    if not changed:
        await query.answer("این مأموریت در دوره فعلی قبلاً تکمیل شده است", show_alert=True)
        return ConversationHandler.END
    await query.answer("تکمیل شد", show_alert=True)
    try:
        if notification_allowed(load_db(), int(uid), "missions"):
            await _telegram_request_with_button_fallback(
                context.bot.send_message,
                int(uid),
                f"🎁 مأموریت «{mission['title']}» تکمیل شد و حداقل {int(mission.get('reward', 0))} امتیاز گرفتید.",
            )
    except TelegramError:
        logger.info("Could not notify manual mission user %s", uid)
    await edit(query, "✅ مأموریت دستی تکمیل و امتیاز ثبت شد.", back("a_missions"))
    return ConversationHandler.END


async def mission_delete(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_MISSIONS):
        return
    query = update.callback_query
    mission_id = query.data.split(":", 1)[1]
    item = with_db(lambda db: delete_managed_mission(db, mission_id))
    if not item:
        await query.answer("مأموریت پیدا نشد", show_alert=True)
        return
    with_db(lambda db: audit(db, query.from_user.id, "mission_delete", str(mission_id)))
    await query.answer("حذف شد", show_alert=True)
    await edit(query, f"✅ مأموریت <b>{esc(item.get('title'))}</b> حذف شد.", back("a_missions"))

# ───────────────────────────── Admin VIP extension ────────────────────────────
async def a_vip_ext(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_VIP_EXTENSION):
        return
    query = update.callback_query
    await query.answer()
    rows = [
        [InlineKeyboardButton("👤 تمدید یک کاربر", callback_data="vip_extend_one")],
        [InlineKeyboardButton("👥 تمدید همه VIPهای فعال", callback_data="vip_extend_all")],
        back("admin_home")[0],
    ]
    await edit(query, "👑 <b>تمدید اشتراک VIP</b>", rows)
    return ConversationHandler.END


async def vip_extend_one_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_VIP_EXTENSION):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    context.user_data["vip_extend_all"] = False
    await edit(query, "شناسه عددی کاربر را وارد کنید:", back("a_vip_ext"))
    return VIP_EXT_UID


async def vip_extend_all_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_VIP_EXTENSION):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    context.user_data["vip_extend_all"] = True
    rows = [[InlineKeyboardButton(f"{days} روز", callback_data=f"vip_days:{days}") for days in (7, 15, 30, 90)], back("a_vip_ext")[0]]
    await edit(query, "مدت تمدید همه کاربران فعال را انتخاب کنید:", rows)
    return VIP_EXT_DAYS


async def vip_extend_uid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_VIP_EXTENSION):
        return ConversationHandler.END
    try:
        uid = parse_positive_int(update.message.text)
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return VIP_EXT_UID
    context.user_data["vip_extend_uid"] = uid
    rows = [[InlineKeyboardButton(f"{days} روز", callback_data=f"vip_days:{days}") for days in (7, 15, 30, 90)]]
    await reply(update, "مدت تمدید را انتخاب کنید:", rows)
    return VIP_EXT_DAYS


async def vip_extend_days(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_VIP_EXTENSION):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    days = int(query.data.split(":", 1)[1])
    extend_all = bool(context.user_data.get("vip_extend_all"))

    if extend_all:
        if operation_requires_approval(load_db(), "bulk_vip_extension"):
            row = with_db(
                lambda db: create_pending_approval(
                    db,
                    "bulk_vip_extension",
                    {"days": days},
                    query.from_user.id,
                    description=f"تمدید همه VIPهای فعال به مدت {days} روز",
                )
            )
            await _notify_pending_approval(context, row)
            await edit(query, "🔐 تمدید گروهی برای تأیید ادمین دوم ارسال شد.", back("a_vip_ext"))
            return ConversationHandler.END

        def extend(db: dict):
            count = 0
            for uid in list(db.get("vip_users", {})):
                if is_vip(db, uid):
                    activate_vip(db, uid, days)
                    count += 1
            audit(db, query.from_user.id, "vip_extend_all", f"{days}d/{count}")
            return count

        count = with_db(extend)
        await edit(query, f"✅ {count} کاربر فعال، {days} روز تمدید شدند.", back("a_vip_ext"))
        return ConversationHandler.END

    uid = context.user_data.get("vip_extend_uid")
    if not uid:
        await query.answer("شناسه کاربر مشخص نیست.", show_alert=True)
        return ConversationHandler.END

    snapshot = load_db()
    if str(uid) not in snapshot.get("users", {}) and str(uid) not in snapshot.get("vip_users", {}):
        await query.answer("کاربر در دیتابیس پیدا نشد.", show_alert=True)
        return ConversationHandler.END
    expiry = projected_vip_expiry(snapshot, uid, days)

    invite_link: str | None = None
    try:
        # Access must be ready before committing the extension. This prevents an
        # active VIP record without a usable way to enter the private channel.
        invite_link = await restore_vip_channel_access(context.bot, int(uid), utc_iso(expiry))
    except TelegramError:
        logger.exception("Could not prepare channel access for VIP extension %s", uid)
        await edit(
            query,
            "❌ تمدید ثبت نشد؛ ساخت لینک ورود یا دسترسی کانال ناموفق بود. دسترسی‌های ربات را بررسی و دوباره تلاش کنید.",
            back("a_vip_ext"),
        )
        return ConversationHandler.END

    def commit_extension(db: dict):
        if str(uid) not in db.get("users", {}) and str(uid) not in db.get("vip_users", {}):
            return None
        record = activate_vip(
            db,
            uid,
            days,
            invite_link=invite_link,
            fixed_expires_at=expiry,
        )
        audit(db, query.from_user.id, "vip_extend_one", f"{uid}/{days}d")
        return record

    try:
        record = with_db(commit_extension)
    except Exception:
        logger.exception("Could not commit VIP extension for %s", uid)
        record = None

    if not record:
        try:
            if invite_link:
                await context.bot.revoke_chat_invite_link(
                    chat_id=SETTINGS.private_channel_id,
                    invite_link=invite_link,
                )
        except TelegramError:
            logger.warning("Could not revoke unused extension invite for %s", uid)
        await edit(query, "❌ ثبت نهایی تمدید انجام نشد؛ هیچ تغییری در اشتراک ثبت نشد.", back("a_vip_ext"))
        return ConversationHandler.END

    user_text = (
        f"✅ اشتراک VIP شما {days} روز تمدید شد. پایان جدید: {display_dt(record['expires_at'])}"
        f"\n🔗 لینک ورود جدید: {invite_link}"
    )
    try:
        await _telegram_request_with_button_fallback(context.bot.send_message, uid, user_text)
    except TelegramError:
        logger.info("Could not notify extended VIP %s", uid)
    await edit(
        query,
        f"✅ کاربر <code>{uid}</code> تا {display_dt(record['expires_at'])} تمدید شد و لینک جدید ساخته شد.",
        back("a_vip_ext"),
    )
    return ConversationHandler.END


# ───────────────────────────── Admin contests ─────────────────────────────────
def _contest_reward_settings(db: dict[str, Any] | None = None) -> dict[str, int]:
    source = (db or load_db()).setdefault("settings", {}).setdefault("contestRewards", {})
    defaults = {"price": 5, "chart": 5, "candle1": 5, "candle2": 3, "candle3": 1}
    result: dict[str, int] = {}
    for key, default in defaults.items():
        try:
            result[key] = min(100_000, max(0, int(source.get(key, default))))
        except (TypeError, ValueError):
            result[key] = default
    return result


def _save_contest_rewards(db: dict[str, Any], values: dict[str, int]) -> dict[str, int]:
    normalized = {key: min(100_000, max(0, int(value))) for key, value in values.items()}
    db.setdefault("settings", {})["contestRewards"] = normalized
    return normalized


async def a_contest(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CONTESTS):
        return
    query = update.callback_query
    await query.answer()
    db = load_db()
    price = with_db(get_unsettled_price_contest)
    chart = db.get("chart_contest", {})
    candle = db.get("candle_contest", {})
    rewards = _contest_reward_settings(db)
    text = (
        "🎯 <b>مدیریت مسابقات</b>\n\n"
        f"قیمت: <b>{esc(price.get('status') if price else 'ندارد')}</b> | جایزه: {rewards['price']}\n"
        f"چارت: <b>{esc(chart.get('status', 'ندارد'))}</b> | جایزه: {rewards['chart']}\n"
        f"کندل: <b>{esc(candle.get('status', 'ندارد'))}</b> | رتبه‌ها: "
        f"{rewards['candle1']}/{rewards['candle2']}/{rewards['candle3']}"
    )
    rows = [
        [
            InlineKeyboardButton("▶️ شروع قیمت", callback_data="price_contest_start"),
            InlineKeyboardButton("⏹ پایان قیمت", callback_data="price_contest_end"),
        ],
        [
            InlineKeyboardButton("▶️ شروع چارت", callback_data="chart_contest_start"),
            InlineKeyboardButton("⏹ پایان چارت", callback_data="chart_contest_end"),
        ],
        [
            InlineKeyboardButton("▶️ شروع کندل", callback_data="candle_contest_start"),
            InlineKeyboardButton("⏹ پایان کندل", callback_data="candle_contest_end"),
        ],
        [InlineKeyboardButton("🎖 تنظیم امتیاز مسابقه‌ها", callback_data="contest_rewards_set")],
        back("admin_home")[0],
    ]
    await edit(query, text, rows)
    return ConversationHandler.END


async def contest_rewards_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CONTESTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    rewards = _contest_reward_settings()
    await edit(
        query,
        "🎖 <b>تنظیم امتیاز مسابقه‌ها</b>\n\n"
        "پنج عدد را به این ترتیب ارسال کنید:\n"
        "قیمت | چارت | کندل رتبه اول | رتبه دوم | رتبه سوم\n\n"
        f"مقادیر فعلی: <code>{rewards['price']} | {rewards['chart']} | {rewards['candle1']} | {rewards['candle2']} | {rewards['candle3']}</code>",
        back("a_contest"),
    )
    return CONTEST_REWARD_INPUT


async def contest_rewards_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CONTESTS):
        return ConversationHandler.END
    parts = [item for item in re.split(r"[,|/\s]+", update.effective_message.text.strip()) if item]
    if len(parts) != 5:
        await reply(update, "❌ دقیقاً پنج عدد بفرستید. مثال: <code>10 | 8 | 10 | 5 | 2</code>")
        return CONTEST_REWARD_INPUT
    try:
        values = [int(item) for item in parts]
    except ValueError:
        await reply(update, "❌ همه مقادیر باید عدد صحیح باشند.")
        return CONTEST_REWARD_INPUT
    if any(value < 0 or value > 100_000 for value in values):
        await reply(update, "❌ هر امتیاز باید بین صفر تا ۱۰۰٬۰۰۰ باشد.")
        return CONTEST_REWARD_INPUT
    payload = dict(zip(("price", "chart", "candle1", "candle2", "candle3"), values, strict=True))
    saved = with_db(lambda db: _save_contest_rewards(db, payload))
    with_db(lambda db: audit(db, update.effective_user.id, "contest_rewards_update", str(saved)))
    await reply(
        update,
        "✅ امتیاز مسابقه‌ها ذخیره شد. این مقادیر برای مسابقه‌های جدید استفاده می‌شوند.",
        [[InlineKeyboardButton("🔙 مسابقه‌ها", callback_data="a_contest")]],
    )
    return ConversationHandler.END


def _contest_duration_rows(prefix: str) -> list[list[InlineKeyboardButton]]:
    values = [(30, "۳۰ دقیقه"), (60, "۱ ساعت"), (360, "۶ ساعت"), (1440, "۲۴ ساعت")]
    default = SETTINGS.default_contest_duration_minutes
    if default not in {item[0] for item in values}:
        values.append((default, f"پیش‌فرض ({default} دقیقه)"))
    return [
        [InlineKeyboardButton(label, callback_data=f"{prefix}:{minutes}") for minutes, label in values[:2]],
        [InlineKeyboardButton(label, callback_data=f"{prefix}:{minutes}") for minutes, label in values[2:]],
        back("a_contest")[0],
    ]


async def price_contest_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CONTESTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    if with_db(get_unsettled_price_contest):
        await query.answer("یک مسابقه قیمت تسویه‌نشده وجود دارد.", show_alert=True)
        return ConversationHandler.END
    rows = [[InlineKeyboardButton(symbol, callback_data=f"pc_symbol:{symbol}")] for symbol in SYMBOLS]
    rows += back("a_contest")
    await edit(query, "نماد مسابقه را انتخاب کنید:", rows)
    return PRICE_CONTEST_SYMBOL


async def price_contest_symbol(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CONTESTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    context.user_data["price_contest"] = {"symbol": query.data.split(":", 1)[1], "question": "", "photo_file_id": None}
    rows = [[InlineKeyboardButton("⏭ بدون رسانه و سؤال", callback_data="pc_media_skip")], back("a_contest")[0]]
    await edit(query, "در صورت نیاز عکس مسابقه را با سؤال در کپشن ارسال کنید؛ یا فقط سؤال متنی بفرستید.", rows)
    return PRICE_CONTEST_MEDIA


async def price_contest_media(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CONTESTS):
        return ConversationHandler.END
    data = context.user_data.get("price_contest")
    if not data:
        await reply(update, "❌ فرایند مسابقه منقضی شده است.")
        return ConversationHandler.END
    if update.message.photo:
        data["photo_file_id"] = update.message.photo[-1].file_id
        data["question"] = (update.message.caption or "").strip()[:500]
    else:
        data["question"] = (update.message.text or "").strip()[:500]
    await reply(update, "مدت مسابقه را انتخاب کنید:", _duration_rows("pc_duration"))
    return PRICE_CONTEST_DURATION


async def price_contest_media_skip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CONTESTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    await edit(query, "مدت مسابقه را انتخاب کنید:", _duration_rows("pc_duration"))
    return PRICE_CONTEST_DURATION


def _duration_rows(prefix: str) -> list[list[InlineKeyboardButton]]:
    return [
        [
            InlineKeyboardButton("۱ ساعت", callback_data=f"{prefix}:60"),
            InlineKeyboardButton("۶ ساعت", callback_data=f"{prefix}:360"),
            InlineKeyboardButton("۲۴ ساعت", callback_data=f"{prefix}:1440"),
        ],
        back("a_contest")[0],
    ]


async def price_contest_duration(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CONTESTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    duration = int(query.data.split(":", 1)[1])
    data = context.user_data.get("price_contest") or {}
    try:
        contest = with_db(
            lambda db: start_price_contest(
                db,
                data["symbol"],
                duration,
                question=data.get("question", ""),
                photo_file_id=data.get("photo_file_id"),
                reward_points=_contest_reward_settings(db)["price"],
            )
        )
    except (ValueError, KeyError) as exc:
        await edit(query, f"❌ {esc(exc)}", back("a_contest"))
        return ConversationHandler.END
    with_db(lambda db: audit(db, query.from_user.id, "price_contest_start", contest["id"]))
    context.user_data.pop("price_contest", None)
    await edit(
        query,
        f"✅ مسابقه {esc(contest['symbol'])} تا {display_dt(contest['ends_at'])} شروع شد. "
        f"جایزه برنده: {int(contest.get('reward_points', 5))} امتیاز.",
        back("a_contest"),
    )
    return ConversationHandler.END


async def price_contest_end(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CONTESTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    contest = with_db(get_unsettled_price_contest)
    if not contest:
        await query.answer("مسابقه تسویه‌نشده‌ای وجود ندارد.", show_alert=True)
        return ConversationHandler.END
    await edit(query, f"قیمت نهایی <b>{esc(contest.get('symbol'))}</b> را وارد کنید:", back("a_contest"))
    return PRICE_CONTEST_FINAL


async def price_contest_final(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CONTESTS):
        return ConversationHandler.END
    try:
        final_price = parse_finite_float(update.message.text, positive=True)
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return PRICE_CONTEST_FINAL
    contest, results = with_db(lambda db: end_price_contest(db, final_price))
    if not contest:
        await reply(update, "❌ مسابقه‌ای برای پایان وجود ندارد.")
        return ConversationHandler.END
    winners = [item for item in results if item.get("points")]
    with_db(
        lambda db: [
            record_user_reward(
                db,
                winner["uid"],
                "جایزه مسابقه قیمت",
                reward_type="points",
                detail=f"{winner['points']} امتیاز",
                source="contest:price",
                reference_id=contest["id"],
            )
            for winner in winners
        ]
    )
    for winner in winners:
        try:
            await _telegram_request_with_button_fallback(context.bot.send_message, int(winner["uid"]), f"🏆 شما برنده مسابقه قیمت شدید و {winner['points']} امتیاز دریافت کردید.")
        except TelegramError:
            logger.info("Could not notify price contest winner %s", winner["uid"])
    with_db(lambda db: audit(db, update.effective_user.id, "price_contest_end", contest["id"]))
    lines = [f"✅ مسابقه با قیمت <b>{final_price}</b> پایان یافت.", f"شرکت‌کننده: {len(results)}"]
    for row in results[:5]:
        lines.append(f"#{row['rank']} | <code>{row['uid']}</code> | {row['guess']} | اختلاف {row['diff']:.6f} | +{row['points']}")
    await reply(update, "\n".join(lines), [[InlineKeyboardButton("🔙 مسابقات", callback_data="a_contest")]])
    return ConversationHandler.END


async def chart_contest_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CONTESTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    existing = load_db().get("chart_contest", {})
    if existing.get("status") in {"active", "awaiting_result"}:
        await query.answer("مسابقه چارت تسویه‌نشده وجود دارد.", show_alert=True)
        return ConversationHandler.END
    await edit(
        query, "عکس چارت را با سؤال در کپشن ارسال کنید؛ یا سؤال را فقط به‌صورت متن بفرستید.", back("a_contest")
    )
    return CHART_CONTEST_INPUT


async def chart_contest_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CONTESTS):
        return ConversationHandler.END
    photo_id = update.message.photo[-1].file_id if update.message.photo else None
    question = (update.message.caption if update.message.photo else update.message.text) or "جهت بعدی بازار؟"
    context.user_data["chart_contest"] = {"question": question[:500], "photo_file_id": photo_id}
    await reply(update, "مدت مسابقه چارت را انتخاب کنید:", _contest_duration_rows("chart_duration"))
    return CHART_CONTEST_DURATION


async def chart_contest_duration(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CONTESTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    data = context.user_data.get("chart_contest")
    if not data:
        await query.answer("اطلاعات مسابقه منقضی شده است.", show_alert=True)
        return ConversationHandler.END
    try:
        minutes = int(query.data.split(":", 1)[1])
        contest = with_db(
            lambda db: start_chart_contest(
                db,
                data["question"],
                data.get("photo_file_id"),
                minutes,
                _contest_reward_settings(db)["chart"],
            )
        )
    except (ValueError, KeyError) as exc:
        await query.answer(str(exc), show_alert=True)
        return ConversationHandler.END
    with_db(lambda db: audit(db, query.from_user.id, "chart_contest_start", f"{contest['id']}:{minutes}m"))
    context.user_data.pop("chart_contest", None)
    await edit(
        query,
        f"✅ مسابقه چارت تا {display_dt(contest['ends_at'])} شروع شد. "
        f"امتیاز هر برنده: {int(contest.get('reward_points', 5))}.",
        back("a_contest"),
    )
    return ConversationHandler.END


async def chart_contest_end(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CONTESTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    contest = load_db().get("chart_contest", {})
    if contest.get("status") not in {"active", "awaiting_result"}:
        await query.answer("مسابقه تسویه‌نشده‌ای وجود ندارد.", show_alert=True)
        return ConversationHandler.END
    rows = [
        [
            InlineKeyboardButton("📈 UP", callback_data="chart_final:UP"),
            InlineKeyboardButton("📉 DOWN", callback_data="chart_final:DOWN"),
            InlineKeyboardButton("➡️ FLAT", callback_data="chart_final:FLAT"),
        ],
        back("a_contest")[0],
    ]
    await edit(query, "پاسخ صحیح را انتخاب کنید:", rows)
    return CHART_CONTEST_FINAL


async def chart_contest_final(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CONTESTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    answer = query.data.split(":", 1)[1]
    try:
        contest, winners = with_db(lambda db: end_chart_contest(db, answer))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return CHART_CONTEST_FINAL
    if not contest:
        await query.answer("مسابقه‌ای وجود ندارد.", show_alert=True)
        return ConversationHandler.END
    with_db(
        lambda db: [
            record_user_reward(
                db,
                uid,
                "جایزه مسابقه چارت",
                reward_type="points",
                detail=f"{int(contest.get('reward_points', 5))} امتیاز",
                source="contest:chart",
                reference_id=contest["id"],
            )
            for uid in winners
        ]
    )
    for uid in winners:
        try:
            await _telegram_request_with_button_fallback(context.bot.send_message, 
                int(uid),
                f"🏆 پاسخ مسابقه چارت شما صحیح بود و {int(contest.get('reward_points', 5))} امتیاز دریافت کردید.",
            )
        except TelegramError:
            logger.info("Could not notify chart winner %s", uid)
    with_db(lambda db: audit(db, query.from_user.id, "chart_contest_end", f"{contest['id']}:{answer}"))
    await edit(query, f"✅ مسابقه با پاسخ <b>{answer}</b> پایان یافت. برندگان: <b>{len(winners)}</b>", back("a_contest"))
    return ConversationHandler.END


async def candle_contest_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CONTESTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    existing = load_db().get("candle_contest", {})
    if existing.get("status") in {"active", "awaiting_result"}:
        await query.answer("مسابقه کندل تسویه‌نشده وجود دارد.", show_alert=True)
        return ConversationHandler.END
    await edit(query, "مدت مسابقه کندل را انتخاب کنید:", _contest_duration_rows("candle_duration"))
    return CANDLE_CONTEST_DURATION


async def candle_contest_duration(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CONTESTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    try:
        minutes = int(query.data.split(":", 1)[1])
        contest = with_db(
            lambda db: start_candle_contest(
                db,
                minutes,
                {
                    1: _contest_reward_settings(db)["candle1"],
                    2: _contest_reward_settings(db)["candle2"],
                    3: _contest_reward_settings(db)["candle3"],
                },
            )
        )
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return ConversationHandler.END
    with_db(lambda db: audit(db, query.from_user.id, "candle_contest_start", f"{contest['id']}:{minutes}m"))
    rewards = contest.get("reward_by_rank", {})
    await edit(
        query,
        f"✅ مسابقه کندل تا {display_dt(contest['ends_at'])} فعال شد. "
        f"امتیاز رتبه‌ها: {rewards.get('1', 0)}/{rewards.get('2', 0)}/{rewards.get('3', 0)}.",
        back("a_contest"),
    )
    return ConversationHandler.END


async def candle_contest_end(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CONTESTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    contest = load_db().get("candle_contest", {})
    if contest.get("status") not in {"active", "awaiting_result"}:
        await query.answer("مسابقه تسویه‌نشده‌ای وجود ندارد.", show_alert=True)
        return ConversationHandler.END
    await edit(query, "قیمت نهایی بسته‌شدن کندل را وارد کنید:", back("a_contest"))
    return CANDLE_CONTEST_FINAL


async def candle_contest_final(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CONTESTS):
        return ConversationHandler.END
    try:
        final_price = parse_finite_float(update.message.text, positive=True)
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return CANDLE_CONTEST_FINAL
    contest, results = with_db(lambda db: end_candle_contest(db, final_price))
    if not contest:
        await reply(update, "❌ مسابقه‌ای وجود ندارد.")
        return ConversationHandler.END
    with_db(
        lambda db: [
            record_user_reward(
                db,
                row["uid"],
                f"رتبه {row['rank']} مسابقه کندل",
                reward_type="points",
                detail=f"{row['points']} امتیاز",
                source="contest:candle",
                reference_id=contest["id"],
            )
            for row in results[:3]
            if int(row.get("points", 0) or 0) > 0
        ]
    )
    for row in results[:3]:
        try:
            await _telegram_request_with_button_fallback(context.bot.send_message, int(row["uid"]), f"🏆 رتبه {row['rank']} مسابقه کندل؛ {row['points']} امتیاز دریافت کردید.")
        except TelegramError:
            logger.info("Could not notify candle winner %s", row["uid"])
    with_db(lambda db: audit(db, update.effective_user.id, "candle_contest_end", contest["id"]))
    lines = [f"✅ مسابقه کندل با قیمت {final_price} پایان یافت."]
    for row in results[:5]:
        lines.append(f"#{row['rank']} | <code>{row['uid']}</code> | {row['guess']} | +{row['points']}")
    await reply(update, "\n".join(lines), [[InlineKeyboardButton("🔙 مسابقات", callback_data="a_contest")]])
    return ConversationHandler.END


# ───────────────────────────── Admin signal flow ──────────────────────────────
async def a_signal(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNALS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    rows = [[InlineKeyboardButton(symbol, callback_data=f"sig_symbol:{symbol}")] for symbol in SYMBOLS]
    rows.append([InlineKeyboardButton("✏️ وارد کردن نماد دلخواه", callback_data="sig_symbol:manual")])
    rows += back("admin_home")
    await edit(query, "📡 نماد سیگنال را انتخاب کنید یا نماد بروکر را دقیقاً وارد کنید:", rows)
    return SIG_SYMBOL


def _signal_side_rows() -> list[list[InlineKeyboardButton]]:
    return [
        [InlineKeyboardButton("🟢 BUY", callback_data="sig_side:buy"), InlineKeyboardButton("🔴 SELL", callback_data="sig_side:sell")],
        back("a_signal")[0],
    ]


async def signal_symbol(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNALS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    value = query.data.split(":", 1)[1]
    if value == "manual":
        context.user_data.pop("signal", None)
        await edit(
            query,
            "✏️ نماد را دقیقاً مطابق نام بروکر وارد کنید؛ مثال: <code>XAUUSD</code>، <code>BTCUSDT</code> یا <code>NAS100.cash</code>",
            back("a_signal"),
        )
        return SIG_SYMBOL

    from modules.signal import normalize_signal_symbol

    context.user_data["signal"] = {"symbol": normalize_signal_symbol(value)}
    await edit(query, "نوع سیگنال را انتخاب کنید:", _signal_side_rows())
    return SIG_TYPE


async def signal_symbol_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNALS):
        return ConversationHandler.END
    from modules.signal import normalize_signal_symbol

    try:
        symbol = normalize_signal_symbol(update.message.text or "")
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return SIG_SYMBOL
    context.user_data["signal"] = {"symbol": symbol}
    await reply(update, f"✅ نماد ثبت شد: <code>{esc(symbol)}</code>\nنوع سیگنال را انتخاب کنید:", _signal_side_rows())
    return SIG_TYPE


async def signal_side(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNALS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    context.user_data["signal"]["side"] = query.data.split(":", 1)[1]
    await edit(query, "📍 قیمت ورود را وارد کنید:", back("a_signal"))
    return SIG_ENTRY


async def signal_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNALS):
        return ConversationHandler.END
    from modules.signal import normalize_signal_price

    try:
        value = normalize_signal_price(update.message.text or "", "قیمت ورود")
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return SIG_ENTRY
    context.user_data["signal"]["entry"] = value
    await reply(update, "🎯 اهداف را با کاما جدا کنید؛ مثال: <code>1920, 1925, 1930</code>")
    return SIG_TP


async def signal_targets(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNALS):
        return ConversationHandler.END
    values = [part.strip() for part in (update.message.text or "").split(",") if part.strip()]
    if not 1 <= len(values) <= 10:
        await reply(update, "❌ بین ۱ تا ۱۰ هدف وارد کنید.")
        return SIG_TP
    from modules.signal import normalize_signal_price, validate_signal_targets

    try:
        values = [normalize_signal_price(value, f"هدف {index}") for index, value in enumerate(values, start=1)]
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return SIG_TP

    data = context.user_data.get("signal", {})
    try:
        validate_signal_targets(data.get("entry", ""), values, data.get("side", ""))
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}\nاهداف را دوباره وارد کنید:")
        return SIG_TP
    context.user_data["signal"]["targets"] = values
    await reply(update, "🛑 حد ضرر را وارد کنید:")
    return SIG_SL


async def signal_stop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNALS):
        return ConversationHandler.END
    from modules.signal import normalize_signal_price, validate_signal_stop

    try:
        value = normalize_signal_price(update.message.text or "", "حد ضرر")
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return SIG_SL

    data = context.user_data.get("signal", {})
    try:
        validate_signal_stop(data.get("entry", ""), value, data.get("side", ""))
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}\nحد ضرر را دوباره وارد کنید:")
        return SIG_SL
    context.user_data["signal"]["stop"] = value
    rows = [
        [
            InlineKeyboardButton("۰.۵٪", callback_data="sig_risk:0.5"),
            InlineKeyboardButton("۱٪", callback_data="sig_risk:1"),
            InlineKeyboardButton("۲٪", callback_data="sig_risk:2"),
        ],
        [InlineKeyboardButton("✏️ دستی", callback_data="sig_risk:manual")],
    ]
    await reply(update, "⚡ درصد ریسک را انتخاب کنید:", rows)
    return SIG_RISK


async def signal_risk_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNALS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    value = query.data.split(":", 1)[1]
    if value == "manual":
        await edit(query, "درصد ریسک را وارد کنید؛ حداکثر ۲۰:", back("a_signal"))
        return SIG_RISK
    context.user_data["signal"]["risk"] = value
    await edit(query, "⏱ تایم‌فریم را وارد کنید؛ مثال: <code>15M</code>، <code>1H</code> یا <code>4H</code>", back("a_signal"))
    return SIG_TIMEFRAME


async def signal_risk_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNALS):
        return ConversationHandler.END
    from modules.signal import normalize_signal_risk

    try:
        value = normalize_signal_risk(update.message.text or "")
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return SIG_RISK
    context.user_data["signal"]["risk"] = value
    await reply(update, "⏱ تایم‌فریم را وارد کنید؛ مثال: <code>15M</code>، <code>1H</code> یا <code>4H</code>", back("a_signal"))
    return SIG_TIMEFRAME



async def signal_timeframe(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNALS):
        return ConversationHandler.END
    value = (update.effective_message.text or "").strip().upper()
    if not 1 <= len(value) <= 10:
        await reply(update, "❌ تایم‌فریم باید ۱ تا ۱۰ کاراکتر باشد.")
        return SIG_TIMEFRAME
    context.user_data["signal"]["timeframe"] = value
    await reply(update, "📊 نوع تحلیل را وارد کنید؛ مثال: <code>TECHNICAL</code>، <code>FUNDAMENTAL</code> یا <code>HYBRID</code>")
    return SIG_ANALYSIS


async def signal_analysis(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNALS):
        return ConversationHandler.END
    value = (update.effective_message.text or "").strip().upper()
    if not 2 <= len(value) <= 18:
        await reply(update, "❌ نوع تحلیل باید ۲ تا ۱۸ کاراکتر باشد.")
        return SIG_ANALYSIS
    context.user_data["signal"]["analysis"] = value
    await reply(update, "⚡ نوسان بازار را وارد کنید؛ مثال: <code>LOW</code>، <code>MEDIUM</code> یا <code>HIGH</code>")
    return SIG_VOLATILITY


async def signal_volatility(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNALS):
        return ConversationHandler.END
    value = (update.effective_message.text or "").strip().upper()
    if not 2 <= len(value) <= 12:
        await reply(update, "❌ نوسان باید ۲ تا ۱۲ کاراکتر باشد.")
        return SIG_VOLATILITY
    context.user_data["signal"]["volatility"] = value
    await reply(update, "🧭 استراتژی را وارد کنید؛ مثال: <code>TREND FOLLOWING</code> یا <code>BREAKOUT</code>")
    return SIG_STRATEGY


async def signal_strategy(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNALS):
        return ConversationHandler.END
    value = (update.effective_message.text or "").strip().upper()
    if not 2 <= len(value) <= 22:
        await reply(update, "❌ استراتژی باید ۲ تا ۲۲ کاراکتر باشد.")
        return SIG_STRATEGY
    context.user_data["signal"]["strategy"] = value
    await reply(update, "💎 میزان اطمینان را وارد کنید؛ مثال: <code>MEDIUM</code> یا <code>HIGH</code>")
    return SIG_CONFIDENCE


async def signal_confidence(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNALS):
        return ConversationHandler.END
    value = (update.effective_message.text or "").strip().upper()
    if not 2 <= len(value) <= 12:
        await reply(update, "❌ میزان اطمینان باید ۲ تا ۱۲ کاراکتر باشد.")
        return SIG_CONFIDENCE
    context.user_data["signal"]["confidence"] = value
    await reply(update, "📝 حداکثر سه نکته را با علامت <code>|</code> جدا کنید. برای بدون توضیح، <code>-</code> بفرستید.")
    return SIG_NOTES


async def signal_notes(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNALS):
        return ConversationHandler.END
    raw = (update.effective_message.text or "").strip()
    notes = [] if raw == "-" else [part.strip()[:180] for part in raw.split("|") if part.strip()][:3]
    context.user_data["signal"]["notes"] = notes
    await reply(update, "مقصد ارسال را انتخاب کنید:", _signal_target_rows())
    return SIG_TARGET


def _signal_target_rows() -> list[list[InlineKeyboardButton]]:
    return [
        [
            InlineKeyboardButton("📢 عمومی", callback_data="sig_target:public"),
            InlineKeyboardButton("🔒 خصوصی", callback_data="sig_target:private"),
            InlineKeyboardButton("🔁 هر دو", callback_data="sig_target:both"),
        ],
        back("a_signal")[0],
    ]


def _signal_preview_text(data: dict[str, Any], target: str) -> str:
    destination = {"public": "📢 کانال عمومی", "private": "🔒 کانال VIP", "both": "🔁 هر دو کانال"}.get(target, target)
    targets = "\n".join(
        f"🎯 TP{index}: <code>{esc(value)}</code>" for index, value in enumerate(data.get("targets", []), start=1)
    )
    side = str(data.get("side") or "").upper()
    return (
        "👁 <b>پیش‌نمایش نهایی سیگنال</b>\n\n"
        f"مقصد: <b>{destination}</b>\n"
        f"نماد: <b>{esc(data.get('symbol'))}</b>\n"
        f"نوع: <b>{esc(side)}</b>\n"
        f"📍 Entry: <code>{esc(data.get('entry'))}</code>\n"
        f"{targets}\n"
        f"🛑 SL: <code>{esc(data.get('stop'))}</code>\n"
        f"⚡ Risk: <b>{esc(data.get('risk'))}%</b>\n"
        f"⏱ Timeframe: <b>{esc(data.get('timeframe', '1H'))}</b>\n"
        f"📊 Analysis: <b>{esc(data.get('analysis', 'TECHNICAL'))}</b>\n\n"
        "شماره سیگنال هنگام انتشار قطعی تخصیص داده می‌شود."
    )


def _signal_preview_rows() -> list[list[InlineKeyboardButton]]:
    return [
        [
            InlineKeyboardButton("✅ انتشار الآن", callback_data="sig_publish_now"),
            InlineKeyboardButton("🕒 زمان‌بندی", callback_data="sig_schedule_start"),
        ],
        [
            InlineKeyboardButton("🎯 تغییر مقصد", callback_data="sig_preview_target"),
            InlineKeyboardButton("❌ لغو", callback_data="a_signal"),
        ],
    ]


async def _publish_signal_payload(
    bot,
    data: dict[str, Any],
    target: str,
    admin_id: int | str,
    *,
    scheduled_id: int | None = None,
) -> tuple[dict[str, Any], list[str]]:
    from modules.signal import create_signal_async, send_signal_with_receipts

    identity = with_db(reserve_signal_identity)
    signal_id = int(identity["id"])
    display_number = int(identity["display_number"])
    cycle_id = int(identity["cycle_id"])
    try:
        signal = await create_signal_async(
            data["symbol"],
            data["entry"],
            list(data["targets"]),
            data["stop"],
            data["side"],
            data["risk"],
            brand_handle=SETTINGS.signal_brand_handle,
            timeframe=data.get("timeframe", "1H"),
            analysis=data.get("analysis", "TECHNICAL"),
            volatility=data.get("volatility", "MEDIUM"),
            strategy=data.get("strategy", "TREND FOLLOWING"),
            confidence=data.get("confidence", "HIGH"),
            notes=data.get("notes") or [],
            signal_id=display_number,
        )
    except Exception:
        with_db(lambda db: release_reserved_signal_number(db, identity))
        raise
    try:
        errors, deliveries = await send_signal_with_receipts(
            bot,
            signal,
            target,
            SETTINGS.public_channel_id,
            SETTINGS.private_channel_id,
        )
    except Exception:
        with_db(lambda db: release_reserved_signal_number(db, identity))
        raise

    def store(db: dict[str, Any]) -> dict[str, Any]:
        requested_channels = [name for name in ("public", "private") if target in {name, "both"}]
        failed_channels = set()
        if any(str(item).startswith("عمومی:") for item in errors):
            failed_channels.add("public")
        if any(str(item).startswith("خصوصی:") for item in errors):
            failed_channels.add("private")
        delivered_channels = [name for name in requested_channels if name not in failed_channels]
        record = register_signal_record(
            db,
            {
                **data,
                "id": signal_id,
                "display_number": display_number,
                "cycle_id": cycle_id,
                "target": target,
                "requested_channels": requested_channels,
                "delivered_channels": delivered_channels,
                "created_at": utc_iso(),
                "admin_id": int(admin_id) if str(admin_id).isdigit() else str(admin_id),
                "errors": list(errors),
                "deliveries": deliveries,
                "lifecycle_history": [],
                "highest_target_hit": 0,
                "scheduled_id": scheduled_id,
            },
        )
        audit(db, admin_id, "send_signal", f"{record['id']}:{data['symbol']}:{target}")
        return record

    stored = with_db(store)
    await _sync_signal_live_status(bot, stored, create_if_missing=True)
    await _sync_smart_pin(bot)
    return stored, errors


async def signal_target(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNALS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    target = query.data.split(":", 1)[1]
    data = context.user_data.get("signal")
    if not data:
        await query.answer("اطلاعات سیگنال منقضی شده است.", show_alert=True)
        return ConversationHandler.END
    context.user_data["signal_target"] = target
    await edit(query, _signal_preview_text(data, target), _signal_preview_rows())
    return SIG_TARGET


async def signal_preview_target(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNALS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    await edit(query, "مقصد ارسال را انتخاب کنید:", _signal_target_rows())
    return SIG_TARGET


async def signal_publish_now(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNALS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer("در حال ساخت و انتشار…")
    data = context.user_data.get("signal")
    target = context.user_data.get("signal_target")
    if not data or target not in {"public", "private", "both"}:
        await edit(query, "❌ اطلاعات پیش‌نمایش منقضی شده است؛ سیگنال را دوباره بسازید.", back("a_signal"))
        return ConversationHandler.END
    try:
        record, errors = await _publish_signal_payload(context.bot, data, target, query.from_user.id)
    except Exception:
        logger.exception("Signal generation failed")
        await edit(query, "❌ ساخت یا ارسال سیگنال انجام نشد. جزئیات در لاگ ثبت شد.", back("admin_home"))
        return ConversationHandler.END
    context.user_data.pop("signal", None)
    context.user_data.pop("signal_target", None)
    if errors:
        text = (
            f"⚠️ سیگنال <code>{signal_reference(signal_display_number(record))}</code> ثبت شد اما بخشی از ارسال ناموفق بود:\n"
            + "\n".join(esc(item) for item in errors)
        )
    else:
        text = (
            "✅ سیگنال با موفقیت منتشر شد.\n"
            f"شناسه پیگیری: <code>{signal_reference(signal_display_number(record))}</code>\n\n"
            "پیام وضعیت زنده زیر سیگنال ساخته شد و از این پس همان پیام بروزرسانی می‌شود."
        )
    await edit(query, text, [[InlineKeyboardButton("📡 مدیریت سیگنال", callback_data=f"sig_result_view:{record['id']}")], *back("a_channel_center")])
    return ConversationHandler.END


async def signal_schedule_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNALS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    if not context.user_data.get("signal") or not context.user_data.get("signal_target"):
        await edit(query, "❌ اطلاعات سیگنال منقضی شده است.", back("a_signal"))
        return ConversationHandler.END
    await edit(
        query,
        "🕒 <b>زمان انتشار را وارد کنید</b>\n\n"
        "قالب کامل: <code>2026-06-27 18:30</code>\n"
        "یا فقط ساعت: <code>18:30</code>؛ اگر ساعت گذشته باشد برای فردا تنظیم می‌شود.\n"
        f"منطقه زمانی: <b>{esc(SETTINGS.timezone)}</b>",
        back("a_signal"),
    )
    return SIG_SCHEDULE_TIME


async def signal_schedule_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNALS):
        return ConversationHandler.END
    data = context.user_data.get("signal")
    target = context.user_data.get("signal_target")
    if not data or target not in {"public", "private", "both"}:
        await reply(update, "❌ اطلاعات سیگنال منقضی شده است.", back("a_signal"))
        return ConversationHandler.END
    try:
        run_at = parse_schedule_time(update.effective_message.text or "", timezone=SETTINGS.timezone)
        row = with_db(
            lambda db: schedule_signal(
                db,
                payload=data,
                target=target,
                run_at=run_at,
                admin_id=update.effective_user.id,
            )
        )
        with_db(lambda db: audit(db, update.effective_user.id, "schedule_signal", f"{row['id']}:{row['run_at']}"))
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return SIG_SCHEDULE_TIME
    context.user_data.pop("signal", None)
    context.user_data.pop("signal_target", None)
    await reply(
        update,
        "✅ سیگنال زمان‌بندی شد.\n"
        f"شناسه زمان‌بندی: <code>Q-{row['id']}</code>\n"
        f"زمان اجرا: <b>{display_dt(row['run_at'])}</b>",
        [[InlineKeyboardButton("🕒 صف زمان‌بندی", callback_data="channel_schedules")], *back("a_channel_center")],
    )
    return ConversationHandler.END



async def a_signal_results(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SIGNAL_RESULTS):
        return
    query = update.callback_query
    await query.answer()
    signals = [
        row
        for row in reversed(load_db().get("signals", []))
        if isinstance(row, dict) and str(row.get("id", "")).isdigit()
    ]
    open_rows = [row for row in signals if str(row.get("status", "open")) not in FINAL_SIGNAL_STATUSES][:20]
    closed_rows = [row for row in signals if str(row.get("status", "open")) in FINAL_SIGNAL_STATUSES][:10]
    rows: list[list[InlineKeyboardButton]] = []
    for row in open_rows:
        rows.append([
            InlineKeyboardButton(
                f"#{signal_display_number(row)} | {row.get('symbol')} | {signal_status_label(str(row.get('status', 'open')))}",
                callback_data=f"sig_result_view:{row.get('id')}",
            )
        ])
    if closed_rows:
        rows.append([InlineKeyboardButton("— آخرین برآیندهای ثبت‌شده —", callback_data="sig_results_noop")])
    for row in closed_rows:
        result_label = signal_status_label(str(row.get("status")))
        rows.append([
            InlineKeyboardButton(
                f"#{signal_display_number(row)} | {row.get('symbol')} | {result_label}",
                callback_data=f"sig_result_view:{row.get('id')}",
            )
        ])
    rows.extend([
        [InlineKeyboardButton("📊 آمار کانال عمومی", callback_data="sig_stats:public"), InlineKeyboardButton("🔒 آمار کانال خصوصی", callback_data="sig_stats:private")],
        [InlineKeyboardButton("🏅 رتبه‌بندی تحلیل‌گران", callback_data="sig_analysts"), InlineKeyboardButton("🤖 ردیابی خودکار", callback_data="sig_tracking")],
        back("admin_home")[0],
    ])
    text = "📈 <b>نتایج سیگنال‌ها</b>\nسیگنال‌های باز را انتخاب و نتیجه نهایی را ثبت کنید."
    if not open_rows:
        text += "\n\nسیگنال بازی وجود ندارد."
    await edit(query, text, rows)


async def a_signal_edit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SIGNAL_EDIT):
        return
    query = update.callback_query
    await query.answer()
    rows_data = [
        row for row in reversed(load_db().get("signals", []))
        if isinstance(row, dict) and str(row.get("id", "")).isdigit()
    ][:40]
    rows = [
        [InlineKeyboardButton(
            f"✏️ #{signal_display_number(row)} | {row.get('symbol')} | {signal_status_label(str(row.get('status', 'open')))}",
            callback_data=f"sig_edit_menu:{row.get('id')}",
        )]
        for row in rows_data
    ]
    if not rows:
        rows.append([InlineKeyboardButton("سیگنالی برای ویرایش وجود ندارد", callback_data="sig_results_noop")])
    rows.append(back("admin_cat:trading")[0])
    await edit(
        query,
        "✏️ <b>ویرایش سیگنال‌های ارسال‌شده</b>\n\nورود، استاپ، تارگت یا توضیح بروزرسانی را تغییر دهید.",
        rows,
    )


async def a_signal_delete(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SIGNAL_DELETE):
        return
    query = update.callback_query
    await query.answer()
    db = load_db()
    combined: dict[int, tuple[dict[str, Any], bool]] = {}
    for archived, source in ((False, db.get("signals", [])), (True, db.get("signal_archive", []))):
        for row in source:
            if not isinstance(row, dict) or not str(row.get("id", "")).isdigit():
                continue
            combined[int(row["id"])] = (row, archived)
    items = sorted(combined.values(), key=lambda item: int(item[0].get("id", 0) or 0), reverse=True)[:50]
    rows: list[list[InlineKeyboardButton]] = []
    for row, archived in items:
        suffix = " | آرشیو" if archived else ""
        rows.append([InlineKeyboardButton(
            f"🗑 #{signal_display_number(row)} | {row.get('symbol')}{suffix}",
            callback_data=f"sig_delete_confirm:{row.get('id')}",
        )])
    if not rows:
        rows.append([InlineKeyboardButton("تاریخچه سیگنال خالی است", callback_data="sig_results_noop")])
    rows.append(back("admin_cat:trading")[0])
    await edit(
        query,
        "🗑 <b>حذف کامل سیگنال</b>\n\nسیگنال از دوره فعلی، آرشیو و انتخاب‌های کاربران حذف می‌شود. پیام کانال نیز در صورت امکان پاک خواهد شد.",
        rows,
    )


async def signal_results_noop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not _has_any_admin_permission(
        user.id, PERMISSION_SIGNAL_RESULTS, PERMISSION_SIGNAL_EDIT, PERMISSION_SIGNAL_DELETE
    ):
        return
    query = update.callback_query
    await query.answer()


def _signal_management_rows(row: dict[str, Any], user_id: int | str | None = None) -> list[list[InlineKeyboardButton]]:
    signal_id = int(row.get("id", 0) or 0)
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton("📍 ورود انجام شد", callback_data=f"sig_lifecycle:{signal_id}:entry_hit"),
            InlineKeyboardButton("🟦 ریسک‌فری", callback_data=f"sig_lifecycle:{signal_id}:breakeven"),
        ]
    ]
    targets = list(row.get("targets", []))[:10]
    target_buttons = [
        InlineKeyboardButton(f"🎯 TP{index}", callback_data=f"sig_lifecycle:{signal_id}:tp{index}")
        for index, _ in enumerate(targets, start=1)
    ]
    rows.extend([target_buttons[index : index + 3] for index in range(0, len(target_buttons), 3)])
    rows.extend(
        [
            [
                InlineKeyboardButton("✂️ بستن بخشی", callback_data=f"sig_lifecycle:{signal_id}:partial_close"),
                InlineKeyboardButton("✋ بستن دستی", callback_data=f"sig_lifecycle:{signal_id}:manual_close"),
            ],
            [
                InlineKeyboardButton("🛑 استاپ", callback_data=f"sig_lifecycle:{signal_id}:stop"),
                InlineKeyboardButton("🚫 ورود نداد", callback_data=f"sig_lifecycle:{signal_id}:no_entry"),
                InlineKeyboardButton("❌ لغو", callback_data=f"sig_lifecycle:{signal_id}:cancelled"),
            ],
        ]
    )
    privileged: list[InlineKeyboardButton] = []
    if user_id is not None and _has_admin_permission(user_id, PERMISSION_SIGNAL_EDIT):
        privileged.append(InlineKeyboardButton("✏️ ویرایش سیگنال", callback_data=f"sig_edit_menu:{signal_id}"))
    privileged.append(InlineKeyboardButton("📐 ثبت درصد و R/R", callback_data=f"sig_metrics:{signal_id}"))
    rows.append(privileged)
    if user_id is not None and _has_admin_permission(user_id, PERMISSION_SIGNAL_DELETE):
        rows.append([InlineKeyboardButton("🗑 حذف کامل از تاریخچه", callback_data=f"sig_delete_confirm:{signal_id}")])
    if str(row.get("status") or "open") != "open":
        rows.append([InlineKeyboardButton("🔄 ری‌استارت کامل نتیجه", callback_data=f"sig_result_reset:{signal_id}")])
    rows.append(back("a_signal_results")[0])
    return rows


def _signal_current_text(row: dict[str, Any]) -> str:
    side = str(row.get("side", "")).upper()
    label = "🟢 BUY" if side == "BUY" else "🔴 SELL"
    targets = "\n".join(
        f"🎯 TP{index}: <code>{esc(value)}</code>" for index, value in enumerate(row.get("targets", []), start=1)
    )
    update_note = f"\n\n📝 بروزرسانی: {esc(row.get('update_note'))}" if row.get("update_note") else ""
    status = signal_status_label(str(row.get("status") or "open"))
    return (
        f"<b>{label} SIGNAL</b>\n"
        f"🆔 شناسه سیگنال: <code>{signal_reference(signal_display_number(row))}</code>\n\n"
        f"📌 <b>{esc(row.get('symbol'))}</b>\n"
        f"📍 Entry: <code>{esc(row.get('entry'))}</code>\n"
        f"{targets}\n"
        f"🛑 SL: <code>{esc(row.get('stop'))}</code>\n"
        f"⚡ Risk: <b>{esc(row.get('risk'))}%</b>\n"
        f"⏱ Timeframe: <b>{esc(row.get('timeframe', '1H'))}</b>\n"
        f"📌 وضعیت: <b>{esc(status)}</b>{update_note}\n\n"
        "<i>مدیریت سرمایه را رعایت کنید.</i>"
    )


def _signal_destination_chat_ids(row: dict[str, Any]) -> list[int]:
    chats = {
        int(item["chat_id"])
        for item in row.get("deliveries", [])
        if isinstance(item, dict) and str(item.get("chat_id", "")).lstrip("-").isdigit()
    }
    if chats:
        return sorted(chats)
    channels = row.get("delivered_channels")
    selected = set(channels) if isinstance(channels, list) else {
        name for name in ("public", "private") if row.get("target") in {name, "both"}
    }
    if "public" in selected and SETTINGS.public_channel_id:
        chats.add(int(SETTINGS.public_channel_id))
    if "private" in selected and SETTINGS.private_channel_id:
        chats.add(int(SETTINGS.private_channel_id))
    return sorted(chats)


async def _refresh_signal_channel_messages(bot, row: dict[str, Any], *, rebuild_media: bool = False) -> int:
    errors = 0
    text = _signal_current_text(row)
    image_path: str | None = None
    if rebuild_media and any(
        isinstance(item, dict) and item.get("message_type") == "photo" for item in row.get("deliveries", [])
    ):
        try:
            from modules.signal import create_signal_async

            rendered = await create_signal_async(
                str(row.get("symbol") or ""),
                str(row.get("entry") or ""),
                [str(value) for value in row.get("targets", [])],
                str(row.get("stop") or ""),
                str(row.get("side") or ""),
                str(row.get("risk") or "1"),
                brand_handle=SETTINGS.signal_brand_handle,
                timeframe=str(row.get("timeframe") or "1H"),
                analysis=str(row.get("analysis") or "TECHNICAL"),
                volatility=str(row.get("volatility") or "MEDIUM"),
                strategy=str(row.get("strategy") or "TREND FOLLOWING"),
                confidence=str(row.get("confidence") or "HIGH"),
                notes=list(row.get("notes") or []),
                signal_id=signal_display_number(row),
            )
            image_path = str(rendered.get("image_path") or "")
        except Exception:
            logger.exception("Could not rebuild signal image #%s", row.get("id"))
            errors += 1

    try:
        for delivery in row.get("deliveries", []):
            if not isinstance(delivery, dict):
                continue
            try:
                if delivery.get("message_type") == "photo":
                    if image_path and os.path.exists(image_path):
                        with open(image_path, "rb") as photo:
                            await bot.edit_message_media(
                                chat_id=int(delivery["chat_id"]),
                                message_id=int(delivery["message_id"]),
                                media=InputMediaPhoto(media=photo, caption=text, parse_mode=ParseMode.HTML),
                            )
                    else:
                        await bot.edit_message_caption(
                            chat_id=int(delivery["chat_id"]),
                            message_id=int(delivery["message_id"]),
                            caption=text,
                            parse_mode=ParseMode.HTML,
                        )
                else:
                    await bot.edit_message_text(
                        chat_id=int(delivery["chat_id"]),
                        message_id=int(delivery["message_id"]),
                        text=text,
                        parse_mode=ParseMode.HTML,
                    )
            except BadRequest as exc:
                if "Message is not modified" not in str(exc):
                    errors += 1
            except (TelegramError, KeyError, TypeError, ValueError):
                errors += 1
    finally:
        if image_path and os.path.exists(image_path):
            try:
                os.remove(image_path)
            except OSError:
                logger.warning("Could not delete rebuilt signal image %s", image_path)
    return errors


def _store_live_status_message(signal_id: int, chat_id: int, original_message_id: int, status_message_id: int) -> None:
    def mutate(db: dict[str, Any]) -> None:
        for signal in db.get("signals", []):
            if not isinstance(signal, dict) or int(signal.get("id", 0) or 0) != int(signal_id):
                continue
            for delivery in signal.get("deliveries", []):
                if not isinstance(delivery, dict):
                    continue
                if int(delivery.get("chat_id", 0) or 0) == int(chat_id) and int(delivery.get("message_id", 0) or 0) == int(original_message_id):
                    delivery["status_message_id"] = int(status_message_id)
                    delivery["status_message_updated_at"] = utc_iso()
                    return
    with_db(mutate)


async def _sync_signal_live_status(bot, row: dict[str, Any], *, create_if_missing: bool = True) -> int:
    settings = get_channel_management(
        load_db(),
        public_channel_id=SETTINGS.public_channel_id,
        private_channel_id=SETTINGS.private_channel_id,
    )
    if not settings.get("live_status", {}).get("enabled", True):
        return 0
    text = live_status_text(row)
    errors = 0
    for delivery in [item for item in row.get("deliveries", []) if isinstance(item, dict)]:
        chat_id = int(delivery.get("chat_id", 0) or 0)
        original_message_id = int(delivery.get("message_id", 0) or 0)
        status_message_id = int(delivery.get("status_message_id", 0) or 0)
        if not chat_id or not original_message_id:
            continue
        if status_message_id:
            try:
                await bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=status_message_id,
                    text=text,
                    parse_mode=ParseMode.HTML,
                )
                continue
            except BadRequest as exc:
                if "Message is not modified" in str(exc):
                    continue
                logger.warning("Live status message missing for signal #%s: %s", row.get("id"), exc)
            except TelegramError:
                logger.exception("Could not edit live status for signal #%s", row.get("id"))
        if not create_if_missing:
            errors += 1
            continue
        try:
            message = await _telegram_request_with_button_fallback(bot.send_message, 
                chat_id=chat_id,
                text=text,
                parse_mode=ParseMode.HTML,
                reply_to_message_id=original_message_id,
                allow_sending_without_reply=True,
            )
            if message is not None and getattr(message, "message_id", None) is not None and int(row.get("id", 0) or 0) > 0:
                _store_live_status_message(
                    int(row.get("id", 0) or 0),
                    chat_id,
                    original_message_id,
                    int(message.message_id),
                )
        except TelegramError:
            logger.exception("Could not create live status for signal #%s", row.get("id"))
            errors += 1
    return errors


async def _sync_smart_pin(bot) -> int:
    db = load_db()
    settings = get_channel_management(
        db,
        public_channel_id=SETTINGS.public_channel_id,
        private_channel_id=SETTINGS.private_channel_id,
    )
    pin = settings.get("smart_pin", {})
    if not pin.get("enabled", True):
        return 0
    errors = 0
    for channel, chat_id in (("public", SETTINGS.public_channel_id), ("private", SETTINGS.private_channel_id)):
        if not chat_id:
            continue
        key = f"{channel}_message_id"
        message_id = int(pin.get(key, 0) or 0)
        text = smart_pin_text(db, channel)
        if message_id:
            existing_ok = False
            try:
                await bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=text, parse_mode=ParseMode.HTML)
                existing_ok = True
            except BadRequest as exc:
                if "Message is not modified" in str(exc):
                    existing_ok = True
            except TelegramError:
                logger.exception("Could not edit smart pin for %s", channel)
            if existing_ok:
                try:
                    await bot.pin_chat_message(chat_id=chat_id, message_id=message_id, disable_notification=True)
                    continue
                except TelegramError:
                    logger.exception("Could not repin smart board for %s", channel)
        try:
            message = await _telegram_request_with_button_fallback(bot.send_message, chat_id=chat_id, text=text, parse_mode=ParseMode.HTML, disable_notification=True)
            await bot.pin_chat_message(chat_id=chat_id, message_id=message.message_id, disable_notification=True)
            with_db(
                lambda database, c=channel, mid=int(message.message_id): set_channel_option(
                    database,
                    "smart_pin",
                    f"{c}_message_id",
                    mid,
                    public_channel_id=SETTINGS.public_channel_id,
                    private_channel_id=SETTINGS.private_channel_id,
                )
            )
        except TelegramError:
            logger.exception("Could not create smart pin for %s", channel)
            errors += 1
    return errors


async def signal_result_view(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SIGNAL_RESULTS):
        return
    query = update.callback_query
    await query.answer()
    signal_id = int(query.data.split(":", 1)[1])
    row = next((item for item in load_db().get("signals", []) if int(item.get("id", 0) or 0) == signal_id), None)
    if not row:
        await query.answer("سیگنال پیدا نشد", show_alert=True)
        return
    history = row.get("lifecycle_history", [])
    lines = [
        f"📡 <b>مدیریت سیگنال #{signal_display_number(row)}</b>",
        f"نماد: <b>{esc(row.get('symbol'))}</b>",
        f"نوع: <b>{esc(str(row.get('side','')).upper())}</b>",
        f"ورود: <code>{esc(row.get('entry'))}</code>",
        f"هدف‌ها: <code>{esc(', '.join(row.get('targets', [])))}</code>",
        f"حد ضرر: <code>{esc(row.get('stop'))}</code>",
        f"وضعیت: <b>{esc(signal_status_label(str(row.get('status','open'))))}</b>",
        f"بالاترین تارگت: <b>TP{int(row.get('highest_target_hit', 0) or 0)}</b>" if row.get("highest_target_hit") else "بالاترین تارگت: <b>هنوز هیچ‌کدام</b>",
        f"سود/زیان ثبت‌شده: <b>{float(row.get('profit_percent', 0) or 0):.2f}%</b>",
        f"R/R: <b>{float(row.get('rr', 0) or 0):.2f}</b>",
        f"تعداد بروزرسانی‌ها: <b>{len(history)}</b>",
    ]
    if row.get("result_note"):
        lines.append(f"یادداشت نتیجه: {esc(row.get('result_note'))}")
    await edit(query, "\n".join(lines), _signal_management_rows(row, query.from_user.id))


def _signal_result_message(row: dict[str, Any]) -> str:
    status = str(row.get("status") or "open")
    icon = {
        "entry_hit": "📍",
        "breakeven": "🟦",
        "partial_close": "✂️",
        "manual_close": "✋",
        "no_entry": "🚫",
        "stop": "🛑",
        "cancelled": "❌",
    }.get(status, "🎯" if status.startswith("tp") else "📌")
    metrics = ""
    if row.get("profit_percent") is not None or row.get("rr") is not None:
        metrics = f"\nسود/زیان: <b>{float(row.get('profit_percent', 0) or 0):.2f}%</b> | R/R: <b>{float(row.get('rr', 0) or 0):.2f}</b>"
    return (
        f"{icon} <b>بروزرسانی سیگنال #{signal_display_number(row)}</b>\n"
        f"نماد: <b>{esc(row.get('symbol'))}</b>\n"
        f"نوع: <b>{esc(str(row.get('side','')).upper())}</b>\n"
        f"وضعیت: <b>{esc(signal_status_label(status))}</b>{metrics}"
    )


async def _publish_signal_update(bot, row: dict[str, Any], message: str) -> int:
    """Update one live reply per signal instead of creating noisy repeated replies."""
    settings = get_channel_management(
        load_db(),
        public_channel_id=SETTINGS.public_channel_id,
        private_channel_id=SETTINGS.private_channel_id,
    )
    if settings.get("live_status", {}).get("enabled", True):
        errors = await _sync_signal_live_status(bot, row, create_if_missing=True)
        errors += await _sync_smart_pin(bot)
        return errors

    errors = 0
    deliveries = [item for item in row.get("deliveries", []) if isinstance(item, dict)]
    for delivery in deliveries:
        try:
            await _telegram_request_with_button_fallback(bot.send_message, 
                chat_id=int(delivery["chat_id"]),
                text=message,
                parse_mode=ParseMode.HTML,
                reply_to_message_id=int(delivery["message_id"]),
                allow_sending_without_reply=True,
            )
        except (TelegramError, KeyError, TypeError, ValueError):
            errors += 1
    errors += await _sync_smart_pin(bot)
    return errors


async def signal_reply_status_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Allow a channel admin to reply to the original signal with a short status."""
    message = update.effective_message
    chat = update.effective_chat
    if not message or not chat or not message.reply_to_message:
        return

    configured_channels = {
        int(chat_id)
        for chat_id in (SETTINGS.public_channel_id, SETTINGS.private_channel_id)
        if chat_id
    }
    if int(chat.id) not in configured_channels:
        return

    db_snapshot = load_db()
    linked = find_signal_by_delivery(db_snapshot, chat.id, message.reply_to_message.message_id)
    if not linked:
        return

    raw_text = message.text or message.caption or ""
    status = parse_signal_reply_status(raw_text, target_count=len(linked.get("targets", [])))
    if not status:
        return

    actor_id: int | str = update.effective_user.id if update.effective_user else f"channel:{chat.id}"

    def apply_status(db: dict[str, Any]) -> dict[str, Any]:
        current = find_signal_by_delivery(db, chat.id, message.reply_to_message.message_id)
        if not current:
            raise ValueError("سیگنال مرتبط پیدا نشد")
        row = set_signal_lifecycle(
            db,
            int(current["id"]),
            status,
            actor_id,
            source="channel_reply",
        )
        audit(db, actor_id, "signal_channel_reply", f"{row['id']}:{status}:{chat.id}")
        return row

    try:
        row = with_db(apply_status)
    except ValueError:
        logger.exception("Could not apply signal status from channel reply")
        return

    errors = await _refresh_signal_channel_messages(context.bot, row)
    errors += await _publish_signal_update(context.bot, row, _signal_result_message(row))
    if errors:
        logger.warning("Signal reply status #%s completed with %s Telegram errors", row.get("id"), errors)


async def signal_lifecycle_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SIGNAL_RESULTS):
        return
    query = update.callback_query
    await query.answer()
    _, signal_id_text, status = query.data.split(":", 2)
    try:
        row = with_db(lambda db: set_signal_lifecycle(db, int(signal_id_text), status, query.from_user.id))
        with_db(lambda db: audit(db, query.from_user.id, "signal_lifecycle", f"{signal_id_text}:{status}"))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    message = _signal_result_message(row)
    errors = await _refresh_signal_channel_messages(context.bot, row)
    errors += await _publish_signal_update(context.bot, row, message)
    suffix = f"\n⚠️ {errors} عملیات کانال ناموفق بود." if errors else "\n✅ کانال‌ها بروزرسانی شدند."
    await edit(query, message + suffix, _signal_management_rows(row, query.from_user.id))


async def signal_delete_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SIGNAL_DELETE):
        return
    query = update.callback_query
    await query.answer()
    signal_id = int(query.data.split(":", 1)[1])
    db = load_db()
    row = next(
        (item for item in [*db.get("signals", []), *db.get("signal_archive", [])]
         if isinstance(item, dict) and int(item.get("id", 0) or 0) == signal_id),
        None,
    )
    if not row:
        await query.answer("سیگنال پیدا نشد", show_alert=True)
        return
    rows = [
        [InlineKeyboardButton("🗑 بله، حذف کامل شود", callback_data=f"sig_delete_execute:{signal_id}")],
        [InlineKeyboardButton("انصراف", callback_data="a_signal_delete")],
    ]
    await edit(
        query,
        f"⚠️ <b>حذف غیرقابل بازگشت سیگنال #{signal_display_number(row)}</b>\n\n"
        f"نماد: <b>{esc(row.get('symbol'))}</b>\n"
        "این عملیات رکورد دوره فعلی، آرشیو، انتخاب کاربران و پیام‌های کانال را تا حد امکان حذف می‌کند. ",
        rows,
    )


async def signal_delete_execute(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SIGNAL_DELETE):
        return
    query = update.callback_query
    await query.answer()
    signal_id = int(query.data.split(":", 1)[1])
    db = load_db()
    row = next(
        (item for item in [*db.get("signals", []), *db.get("signal_archive", [])]
         if isinstance(item, dict) and int(item.get("id", 0) or 0) == signal_id),
        None,
    )
    if not row:
        await query.answer("سیگنال پیدا نشد", show_alert=True)
        return

    telegram_errors = 0
    deleted_message_keys: set[tuple[int, int]] = set()
    for delivery in row.get("deliveries", []):
        if not isinstance(delivery, dict):
            continue
        try:
            chat_id = int(delivery.get("chat_id", 0) or 0)
        except (TypeError, ValueError):
            continue
        for key in ("status_message_id", "message_id"):
            try:
                message_id = int(delivery.get(key, 0) or 0)
            except (TypeError, ValueError):
                message_id = 0
            pair = (chat_id, message_id)
            if not chat_id or not message_id or pair in deleted_message_keys:
                continue
            deleted_message_keys.add(pair)
            try:
                await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
            except BadRequest as exc:
                if "message to delete not found" not in str(exc).lower():
                    telegram_errors += 1
            except TelegramError:
                telegram_errors += 1

    try:
        result = with_db(lambda database: delete_signal_permanently(database, signal_id, query.from_user.id))
        with_db(lambda database: audit(database, query.from_user.id, "signal_delete_permanent", str(signal_id)))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    telegram_errors += await _sync_smart_pin(context.bot)
    removed = result["signal"]
    suffix = f"\n⚠️ {telegram_errors} پیام کانال حذف یا بروزرسانی نشد." if telegram_errors else "\n✅ پیام‌های قابل‌دسترسی کانال نیز حذف شدند."
    await edit(
        query,
        f"✅ سیگنال <b>#{signal_display_number(removed)}</b> از تاریخچه حذف شد.\n"
        f"انتخاب حذف‌شده کاربران: <b>{result['removed_choices']}</b>{suffix}",
        [[InlineKeyboardButton("🗑 بازگشت به حذف سیگنال", callback_data="a_signal_delete")], back("admin_cat:trading")[0]],
    )


async def signal_edit_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SIGNAL_EDIT):
        return
    query = update.callback_query
    await query.answer()
    signal_id = int(query.data.split(":", 1)[1])
    row = next(
        (item for item in load_db().get("signals", []) if isinstance(item, dict) and int(item.get("id", 0) or 0) == signal_id),
        None,
    )
    if not row:
        await query.answer("سیگنال در دوره فعلی پیدا نشد", show_alert=True)
        return
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton("📍 تغییر نقطه ورود", callback_data=f"sig_edit:{signal_id}:entry"),
            InlineKeyboardButton("🛑 تغییر حد ضرر", callback_data=f"sig_edit:{signal_id}:stop"),
        ]
    ]
    target_buttons = [
        InlineKeyboardButton(
            f"🎯 تغییر TP{index} ({value})",
            callback_data=f"sig_edit:{signal_id}:target_{index}",
        )
        for index, value in enumerate(row.get("targets", [])[:10], start=1)
    ]
    rows.extend([target_buttons[index : index + 2] for index in range(0, len(target_buttons), 2)])
    rows.extend(
        [
            [
                InlineKeyboardButton("➕ افزودن تارگت", callback_data=f"sig_edit:{signal_id}:add_target"),
                InlineKeyboardButton("📝 توضیح بروزرسانی", callback_data=f"sig_edit:{signal_id}:note"),
            ],
            [InlineKeyboardButton("🔙 فهرست ویرایش", callback_data="a_signal_edit")],
        ]
    )
    await edit(
        query,
        f"✏️ <b>ویرایش سیگنال #{signal_display_number(row)}</b>\n\n"
        f"ورود: <code>{esc(row.get('entry'))}</code>\n"
        f"استاپ: <code>{esc(row.get('stop'))}</code>\n"
        f"تارگت‌ها: <code>{esc(', '.join(str(x) for x in row.get('targets', [])))}</code>\n\n"
        "موردی را که می‌خواهید تغییر دهید انتخاب کنید:",
        rows,
    )


async def signal_edit_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNAL_EDIT):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    _, signal_id, field = query.data.split(":", 2)
    context.user_data["signal_edit_id"] = int(signal_id)
    context.user_data["signal_edit_field"] = field
    prompts = {
        "stop": "حد ضرر جدید را وارد کنید:",
        "entry": "قیمت ورود جدید را وارد کنید:",
        "add_target": "تارگت جدید را وارد کنید:",
        "note": "متن بروزرسانی برای کاربران را وارد کنید:",
    }
    prompt = prompts.get(field)
    if field.startswith("target_") and field.split("_", 1)[1].isdigit():
        prompt = f"قیمت جدید TP{int(field.split('_', 1)[1])} را وارد کنید:"
    await edit(query, prompt or "مقدار جدید را وارد کنید:", back(f"sig_edit_menu:{signal_id}"))
    return SIGNAL_EDIT_INPUT


async def signal_edit_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNAL_EDIT):
        return ConversationHandler.END
    signal_id = context.user_data.get("signal_edit_id")
    field = context.user_data.get("signal_edit_field")
    value = (update.effective_message.text or "").strip()
    try:
        if field in {"stop", "entry", "add_target"} or str(field).startswith("target_"):
            from modules.signal import normalize_signal_price

            value = normalize_signal_price(value, "قیمت")
        row = with_db(lambda db: edit_signal(db, signal_id, update.effective_user.id, field, value))
        with_db(lambda db: audit(db, update.effective_user.id, "signal_edit", f"{signal_id}:{field}"))
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return SIGNAL_EDIT_INPUT
    errors = await _refresh_signal_channel_messages(context.bot, row, rebuild_media=field in {"stop", "entry", "add_target"} or str(field).startswith("target_"))
    update_message = f"✏️ <b>سیگنال #{signal_display_number(row)} بروزرسانی شد</b>\n{esc(str(row.get('update_note') or field))}"
    errors += await _publish_signal_update(context.bot, row, update_message)
    context.user_data.pop("signal_edit_id", None)
    context.user_data.pop("signal_edit_field", None)
    await reply(
        update,
        f"✅ سیگنال ویرایش شد.{' تعداد خطای کانال: ' + str(errors) if errors else ''}",
        [[InlineKeyboardButton("🔙 فهرست ویرایش", callback_data="a_signal_edit")]],
    )
    return ConversationHandler.END


async def signal_metrics_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNAL_RESULTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    signal_id = int(query.data.split(":", 1)[1])
    context.user_data["signal_metrics_id"] = signal_id
    await edit(
        query,
        "اطلاعات را با قالب زیر بفرستید:\n"
        "<code>سود/زیان درصد | R/R | بیشترین سود شناور | بیشترین ضرر شناور | توضیح</code>\n\n"
        "مثال: <code>2.5 | 1.8 | 3.2 | -0.6 | خروج کامل در TP2</code>",
        back(f"sig_result_view:{signal_id}"),
    )
    return SIGNAL_METRICS_INPUT


async def signal_metrics_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_SIGNAL_RESULTS):
        return ConversationHandler.END
    parts = [part.strip() for part in (update.effective_message.text or "").split("|", 4)]
    if len(parts) != 5:
        await reply(update, "❌ قالب صحیح نیست.")
        return SIGNAL_METRICS_INPUT
    try:
        profit, rr, favorable, adverse = [float(value.replace(",", "")) for value in parts[:4]]
        signal_id = int(context.user_data["signal_metrics_id"])
        row = with_db(
            lambda db: set_signal_metrics(
                db,
                signal_id,
                update.effective_user.id,
                profit_percent=profit,
                rr=rr,
                max_favorable=favorable,
                max_adverse=adverse,
                note=parts[4],
            )
        )
        with_db(lambda db: audit(db, update.effective_user.id, "signal_metrics", str(signal_id)))
    except (ValueError, KeyError) as exc:
        await reply(update, f"❌ {esc(exc)}")
        return SIGNAL_METRICS_INPUT
    context.user_data.pop("signal_metrics_id", None)
    await reply(
        update,
        f"✅ جزئیات نتیجه سیگنال #{signal_display_number(row)} ثبت شد.\n{_signal_result_message(row)}",
        [[InlineKeyboardButton("🔙 سیگنال", callback_data=f"sig_result_view:{signal_id}")]],
    )
    return ConversationHandler.END


async def signal_result_set_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SIGNAL_RESULTS):
        return
    query = update.callback_query
    await query.answer()
    _, signal_id_text, result = query.data.split(":", 2)
    status = "tp1" if result == "target" else result
    try:
        row = with_db(lambda db: set_signal_lifecycle(db, int(signal_id_text), status, query.from_user.id))
        with_db(lambda db: audit(db, query.from_user.id, "signal_result", f"{signal_id_text}:{status}"))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    message = _signal_result_message(row)
    errors = await _refresh_signal_channel_messages(context.bot, row)
    errors += await _publish_signal_update(context.bot, row, message)
    await _sync_smart_pin(context.bot)
    suffix = f"\n⚠️ بروزرسانی نتیجه در {errors} عملیات کانال ناموفق بود." if errors else "\n✅ پیام اصلی، وضعیت زنده و برد کانال بروزرسانی شدند."
    rows = [
        [InlineKeyboardButton("🔄 ری‌استارت و ثبت مجدد برآیند", callback_data=f"sig_result_reset:{row.get('id')}")],
        back("a_signal_results")[0],
    ]
    await edit(query, message + suffix, rows)


async def signal_result_reset_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SIGNAL_RESULTS):
        return
    query = update.callback_query
    await query.answer()
    signal_id = int(query.data.split(":", 1)[1])
    try:
        row = with_db(lambda db: reset_signal_result(db, signal_id, query.from_user.id))
        with_db(lambda db: audit(db, query.from_user.id, "signal_result_reset", str(signal_id)))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    errors = await _refresh_signal_channel_messages(context.bot, row)
    errors += await _sync_signal_live_status(context.bot, row)
    await _sync_smart_pin(context.bot)
    rows = _signal_management_rows(row, query.from_user.id)
    warning = f"\n⚠️ {errors} عملیات بروزرسانی کانال ناموفق بود." if errors else "\n✅ پیام اصلی و وضعیت زنده نیز پاک‌سازی شدند."
    await edit(
        query,
        f"🔄 برآیند سیگنال <code>#{signal_display_number(row)}</code> ری‌استارت شد.\nنتیجه جدید را انتخاب کنید:\n\n"
        f"نماد: <b>{esc(row.get('symbol'))}</b>{warning}",
        rows,
    )


def _signal_stats_text(db: dict[str, Any], channel: str, days: int | None = None) -> str:
    stats = signal_channel_stats(db, channel, days=days)
    title = "کانال عمومی" if channel == "public" else "کانال خصوصی"
    period_title = "کل دوره" if days is None else f"{days} روز اخیر"
    reset_at = signal_channel_stats_reset_at(db, channel)
    reset_line = f"\nشروع برآیند فعلی: <b>{display_dt(reset_at)}</b>" if reset_at else ""
    return (
        f"📊 <b>برآیند دقیق سیگنال‌های {title}</b>\n"
        f"بازه: <b>{period_title}</b>{reset_line}\n\n"
        f"کل سیگنال‌ها: <b>{stats['total']}</b>\n"
        f"⏳ در انتظار ورود: <b>{stats['waiting_entry']}</b>\n"
        f"📍 معامله فعال: <b>{stats['active_trade']}</b>\n\n"
        f"🏆 برد کامل: <b>{stats['full_win']}</b>\n"
        f"✅ برد جزئی: <b>{stats['partial_win']}</b>\n"
        f"🟦 سربه‌سر: <b>{stats['breakeven']}</b>\n"
        f"🛑 زیان: <b>{stats['loss']}</b>\n"
        f"🚫 بدون ورود: <b>{stats['no_entry']}</b>\n"
        f"❌ لغوشده: <b>{stats['cancelled']}</b>\n\n"
        f"📈 نرخ برد معاملات تعیین‌تکلیف‌شده: <b>{stats['win_rate']:.1f}%</b>\n"
        f"💹 مجموع سود/زیان ثبت‌شده: <b>{stats['profit_percent_sum']:+.2f}%</b>\n"
        f"📐 میانگین R/R ثبت‌شده: <b>{stats['average_rr']:.2f}</b>"
    )


async def signal_stats_view(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SIGNAL_RESULTS):
        return
    query = update.callback_query
    await query.answer()
    channel = query.data.split(":", 1)[1]
    text = _signal_stats_text(load_db(), channel)
    rows = [
        [InlineKeyboardButton("📤 ارسال برآیند کل دوره", callback_data=f"sig_stats_send:{channel}:all")],
        [InlineKeyboardButton("📤 ارسال برآیند ۷ روزه", callback_data=f"sig_stats_send:{channel}:7"), InlineKeyboardButton("📤 ارسال برآیند ۳۰ روزه", callback_data=f"sig_stats_send:{channel}:30")],
        [InlineKeyboardButton("🔄 شروع مجدد برآیند این کانال", callback_data=f"sig_stats_reset:{channel}")],
        back("a_signal_results")[0],
    ]
    await edit(query, text, rows)


async def signal_stats_reset(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SIGNAL_RESULTS):
        return
    query = update.callback_query
    await query.answer()
    channel = query.data.split(":", 1)[1]
    reset_at = with_db(lambda db: reset_signal_channel_stats(db, channel, query.from_user.id))
    with_db(lambda db: audit(db, query.from_user.id, "signal_stats_reset", f"{channel}:{reset_at}"))
    text = _signal_stats_text(load_db(), channel)
    rows = [
        [InlineKeyboardButton("📤 ارسال برآیند کل دوره", callback_data=f"sig_stats_send:{channel}:all")],
        [InlineKeyboardButton("📤 ارسال برآیند ۷ روزه", callback_data=f"sig_stats_send:{channel}:7"), InlineKeyboardButton("📤 ارسال برآیند ۳۰ روزه", callback_data=f"sig_stats_send:{channel}:30")],
        [InlineKeyboardButton("🔄 شروع مجدد برآیند این کانال", callback_data=f"sig_stats_reset:{channel}")],
        back("a_signal_results")[0],
    ]
    await edit(query, "✅ مبنای برآیند از همین لحظه شروع شد.\n\n" + text, rows)


async def signal_stats_send(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SIGNAL_RESULTS):
        return
    query = update.callback_query
    await query.answer()
    _, channel, period = query.data.split(":", 2)
    days = None if period == "all" else int(period)
    text = _signal_stats_text(load_db(), channel, days=days)
    chat_id = SETTINGS.public_channel_id if channel == "public" else SETTINGS.private_channel_id
    try:
        await _telegram_request_with_button_fallback(context.bot.send_message, chat_id, text, parse_mode=ParseMode.HTML)
    except TelegramError:
        await query.answer("ارسال گزارش ناموفق بود", show_alert=True)
        return
    await query.answer("گزارش ارسال شد", show_alert=True)



async def _channel_runtime_snapshot(bot, channel: str, chat_id: int) -> dict[str, Any]:
    result: dict[str, Any] = {"channel": channel, "chat_id": chat_id, "healthy": False, "members": None, "title": "—", "error": ""}
    try:
        chat = await bot.get_chat(chat_id)
        result["title"] = str(chat.title or chat.username or chat_id)
        result["members"] = await bot.get_chat_member_count(chat_id)
        me = await bot.get_me()
        membership = await bot.get_chat_member(chat_id, me.id)
        status = str(membership.status)
        result["healthy"] = status in {"creator", "administrator"}
        result["admin_status"] = status
        result["can_post"] = bool(getattr(membership, "can_post_messages", True))
        result["can_edit"] = bool(getattr(membership, "can_edit_messages", True))
        result["can_pin"] = bool(getattr(membership, "can_pin_messages", True))
    except TelegramError as exc:
        result["error"] = str(exc)[:180]
    return result


def _channel_db_metrics(db: dict[str, Any], channel: str) -> dict[str, Any]:
    rows = [row for row in db.get("signals", []) if isinstance(row, dict)]
    selected: list[dict[str, Any]] = []
    for row in rows:
        delivered = row.get("delivered_channels")
        if isinstance(delivered, list):
            if channel in delivered:
                selected.append(row)
        elif row.get("target") in {channel, "both"}:
            selected.append(row)
    active = sum(1 for row in selected if str(row.get("status") or "open") not in FINAL_SIGNAL_STATUSES)
    failures = 0
    for row in rows:
        requested = row.get("requested_channels")
        delivered = row.get("delivered_channels")
        if isinstance(requested, list) and channel in requested and (not isinstance(delivered, list) or channel not in delivered):
            failures += 1
    latest = max((parse_dt(row.get("created_at")) for row in selected), default=None)
    return {"active": active, "failures": failures, "latest": latest, "total": len(selected)}


async def a_channel_center(
    update: Update, context: ContextTypes.DEFAULT_TYPE, *, answer_query: bool = True
) -> None:
    if not await require_admin(update, PERMISSION_CHANNEL_MANAGEMENT):
        return
    query = update.callback_query
    if answer_query:
        await query.answer("در حال بررسی کانال‌ها…")
    with_db(
        lambda db: ensure_channel_management(
            db,
            public_channel_id=SETTINGS.public_channel_id,
            private_channel_id=SETTINGS.private_channel_id,
        )
    )
    public, private = await asyncio.gather(
        _channel_runtime_snapshot(context.bot, "public", SETTINGS.public_channel_id),
        _channel_runtime_snapshot(context.bot, "private", SETTINGS.private_channel_id),
    )
    db = load_db()
    public_metrics = _channel_db_metrics(db, "public")
    private_metrics = _channel_db_metrics(db, "private")
    settings = get_channel_management(
        db,
        public_channel_id=SETTINGS.public_channel_id,
        private_channel_id=SETTINGS.private_channel_id,
    )
    schedules = scheduled_signal_rows(db)
    force = settings.get("force_join", {})
    smart = settings.get("smart_pin", {})
    live = settings.get("live_status", {})

    def channel_block(icon: str, title: str, runtime: dict[str, Any], metrics: dict[str, Any]) -> str:
        health = "🟢 سالم" if runtime.get("healthy") and runtime.get("can_post") else "🔴 نیازمند بررسی"
        members = f"{int(runtime['members']):,}" if isinstance(runtime.get("members"), int) else "نامشخص"
        last_send = display_dt(metrics["latest"]) if metrics.get("latest") else "هنوز ارسالی ثبت نشده"
        return (
            f"{icon} <b>{title}</b>\n"
            f"وضعیت اتصال: <b>{health}</b>\n"
            f"اعضا: <b>{members}</b>\n"
            f"آخرین ارسال: <b>{last_send}</b>\n"
            f"سیگنال فعال: <b>{metrics['active']}</b> | ارسال ناموفق: <b>{metrics['failures']}</b>"
        )

    text = (
        "📺 <b>مرکز مدیریت کانال</b>\n\n"
        + channel_block("📢", "کانال عمومی", public, public_metrics)
        + "\n\n"
        + channel_block("🔒", "کانال VIP", private, private_metrics)
        + "\n\n"
        f"🕒 صف زمان‌بندی: <b>{len(schedules)}</b>\n"
        f"📌 پین هوشمند: <b>{'فعال' if smart.get('enabled', True) else 'خاموش'}</b>\n"
        f"📊 پیام وضعیت زنده: <b>{'فعال' if live.get('enabled', True) else 'خاموش'}</b>\n"
        f"🔐 عضویت اجباری: <b>{'فعال' if force.get('enabled') else 'خاموش'}</b>"
    )
    rows = [
        [InlineKeyboardButton("📋 برد سیگنال‌ها", callback_data="sig_board:all:0"), InlineKeyboardButton("🕒 زمان‌بندی‌ها", callback_data="channel_schedules")],
        [InlineKeyboardButton("📌 بروزرسانی پین", callback_data="channel_pin_refresh"), InlineKeyboardButton("⚙️ تنظیم پین", callback_data="channel_pin_toggle")],
        [InlineKeyboardButton("📊 وضعیت زنده", callback_data="channel_live_toggle"), InlineKeyboardButton("🔐 عضویت اجباری", callback_data="force_join_panel")],
        [InlineKeyboardButton("📈 آمار عمومی", callback_data="sig_stats:public"), InlineKeyboardButton("📈 آمار VIP", callback_data="sig_stats:private")],
        [InlineKeyboardButton("🔄 بروزرسانی مرکز", callback_data="a_channel_center")],
        back("admin_home")[0],
    ]
    await edit(query, text, rows)


async def signal_board(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_CHANNEL_MANAGEMENT):
        return
    query = update.callback_query
    await query.answer()
    _, channel, page_text = query.data.split(":", 2)
    rows_data, page, total_pages = signal_board_page(load_db(), channel=channel, page=int(page_text), page_size=8)
    label = {"all": "همه کانال‌ها", "public": "عمومی", "private": "VIP"}[channel]
    text = f"📋 <b>برد سیگنال‌های فعال</b>\nفیلتر: <b>{label}</b> | صفحه {page + 1} از {total_pages}\n\n"
    if rows_data:
        text += "هر سیگنال را برای مدیریت سریع انتخاب کنید."
    else:
        text += "سیگنال فعالی در این بخش وجود ندارد."
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton("همه", callback_data="sig_board:all:0"),
            InlineKeyboardButton("عمومی", callback_data="sig_board:public:0"),
            InlineKeyboardButton("VIP", callback_data="sig_board:private:0"),
        ]
    ]
    for item in rows_data:
        highest = int(item.get("highest_target_hit", 0) or 0)
        state = f"TP{highest}" if highest else signal_status_label(str(item.get("status") or "open"))
        age = signal_age_minutes(item)
        rows.append([
            InlineKeyboardButton(
                f"#{item.get('id')} | {item.get('symbol')} | {state} | {age}دقیقه",
                callback_data=f"sig_result_view:{item.get('id')}",
            )
        ])
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️ قبلی", callback_data=f"sig_board:{channel}:{page - 1}"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton("بعدی ➡️", callback_data=f"sig_board:{channel}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton("🔄 بروزرسانی", callback_data=f"sig_board:{channel}:{page}")])
    rows.append(back("a_channel_center")[0])
    await edit(query, text, rows)


async def channel_schedules(
    update: Update, context: ContextTypes.DEFAULT_TYPE, *, answer_query: bool = True
) -> None:
    if not await require_admin(update, PERMISSION_CHANNEL_MANAGEMENT):
        return
    query = update.callback_query
    if answer_query:
        await query.answer()
    schedules = scheduled_signal_rows(load_db())[:20]
    rows: list[list[InlineKeyboardButton]] = []
    lines = ["🕒 <b>صف انتشار زمان‌بندی‌شده</b>", ""]
    if not schedules:
        lines.append("موردی در صف وجود ندارد.")
    for item in schedules:
        payload = item.get("payload", {}) if isinstance(item.get("payload"), dict) else {}
        status = {"pending": "⏳", "processing": "🔄", "failed": "⚠️"}.get(str(item.get("status")), "•")
        lines.append(
            f"{status} <code>Q-{item.get('id')}</code> | <b>{esc(payload.get('symbol') or '-')}</b> | "
            f"{display_dt(item.get('run_at'))} | تلاش {int(item.get('attempts', 0) or 0)}"
        )
        if item.get("status") in {"pending", "failed"}:
            rows.append([InlineKeyboardButton(f"❌ لغو Q-{item.get('id')}", callback_data=f"channel_schedule_cancel:{item.get('id')}")])
    rows.append([InlineKeyboardButton("➕ ساخت سیگنال زمان‌بندی‌شده", callback_data="a_signal")])
    rows.append(back("a_channel_center")[0])
    await edit(query, "\n".join(lines), rows)


async def channel_schedule_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_CHANNEL_MANAGEMENT):
        return
    query = update.callback_query
    schedule_id = int(query.data.split(":", 1)[1])
    try:
        with_db(lambda db: update_scheduled_signal(db, schedule_id, status="cancelled"))
        with_db(lambda db: audit(db, query.from_user.id, "cancel_scheduled_signal", str(schedule_id)))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await query.answer("ارسال زمان‌بندی‌شده لغو شد", show_alert=True)
    await channel_schedules(update, context, answer_query=False)


async def channel_pin_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_CHANNEL_MANAGEMENT):
        return
    query = update.callback_query
    current = get_channel_management(
        load_db(), public_channel_id=SETTINGS.public_channel_id, private_channel_id=SETTINGS.private_channel_id
    ).get("smart_pin", {}).get("enabled", True)
    enabled = not bool(current)
    with_db(
        lambda db: set_channel_option(
            db,
            "smart_pin",
            "enabled",
            enabled,
            public_channel_id=SETTINGS.public_channel_id,
            private_channel_id=SETTINGS.private_channel_id,
        )
    )
    if enabled:
        await _sync_smart_pin(context.bot)
    else:
        settings = get_channel_management(
            load_db(), public_channel_id=SETTINGS.public_channel_id, private_channel_id=SETTINGS.private_channel_id
        ).get("smart_pin", {})
        for channel, chat_id in (("public", SETTINGS.public_channel_id), ("private", SETTINGS.private_channel_id)):
            message_id = int(settings.get(f"{channel}_message_id", 0) or 0)
            if message_id:
                try:
                    await context.bot.unpin_chat_message(chat_id=chat_id, message_id=message_id)
                except TelegramError:
                    logger.warning("Could not unpin smart board in %s", channel)
    await query.answer("پین هوشمند فعال شد" if enabled else "پین هوشمند خاموش شد", show_alert=True)
    await a_channel_center(update, context, answer_query=False)


async def channel_pin_refresh(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_CHANNEL_MANAGEMENT):
        return
    query = update.callback_query
    errors = await _sync_smart_pin(context.bot)
    await query.answer("پین‌ها بروزرسانی شدند" if not errors else f"{errors} خطا در بروزرسانی پین", show_alert=True)
    await a_channel_center(update, context, answer_query=False)


async def channel_live_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_CHANNEL_MANAGEMENT):
        return
    query = update.callback_query
    current = get_channel_management(
        load_db(), public_channel_id=SETTINGS.public_channel_id, private_channel_id=SETTINGS.private_channel_id
    ).get("live_status", {}).get("enabled", True)
    enabled = not bool(current)
    with_db(
        lambda db: set_channel_option(
            db,
            "live_status",
            "enabled",
            enabled,
            public_channel_id=SETTINGS.public_channel_id,
            private_channel_id=SETTINGS.private_channel_id,
        )
    )
    if enabled:
        for row in signal_board_page(load_db(), channel="all", page=0, page_size=20)[0]:
            await _sync_signal_live_status(context.bot, row, create_if_missing=True)
    await query.answer("پیام وضعیت زنده فعال شد" if enabled else "پیام وضعیت زنده خاموش شد", show_alert=True)
    await a_channel_center(update, context, answer_query=False)


async def force_join_panel(
    update: Update, context: ContextTypes.DEFAULT_TYPE, *, answer_query: bool = True
) -> None:
    if not await require_admin(update, PERMISSION_CHANNEL_MANAGEMENT):
        return
    query = update.callback_query
    if answer_query:
        await query.answer()
    row = get_channel_management(
        load_db(), public_channel_id=SETTINGS.public_channel_id, private_channel_id=SETTINGS.private_channel_id
    ).get("force_join", {})
    link = esc(row.get("invite_link") or "تنظیم نشده")
    text = (
        "🔐 <b>مدیریت عضویت اجباری</b>\n\n"
        f"وضعیت: <b>{'فعال' if row.get('enabled') else 'خاموش'}</b>\n"
        f"کانال بررسی: <code>{int(row.get('channel_id', 0) or 0)}</code>\n"
        f"عنوان: <b>{esc(row.get('title') or 'کانال رسمی')}</b>\n"
        f"لینک عضویت: <code>{link}</code>\n\n"
        "ربات باید در کانال ادمین باشد تا بتواند عضویت کاربران را بررسی کند."
    )
    rows = [
        [InlineKeyboardButton("روشن/خاموش", callback_data="force_join_toggle"), InlineKeyboardButton("🔗 تنظیم لینک", callback_data="force_join_link_start")],
        [InlineKeyboardButton("🧪 بررسی دسترسی ربات", callback_data="force_join_test")],
        back("a_channel_center")[0],
    ]
    await edit(query, text, rows)


async def force_join_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_CHANNEL_MANAGEMENT):
        return
    query = update.callback_query
    current = get_channel_management(
        load_db(), public_channel_id=SETTINGS.public_channel_id, private_channel_id=SETTINGS.private_channel_id
    ).get("force_join", {})
    enabled = not bool(current.get("enabled"))
    if enabled and not str(current.get("invite_link") or "").strip():
        await query.answer("ابتدا لینک عضویت کانال را تنظیم کنید", show_alert=True)
        return
    with_db(
        lambda db: set_force_join(
            db,
            enabled=enabled,
            channel_id=SETTINGS.public_channel_id,
            public_channel_id=SETTINGS.public_channel_id,
            private_channel_id=SETTINGS.private_channel_id,
        )
    )
    context.application.bot_data.pop("force_join_cache", None)
    with_db(lambda db: audit(db, query.from_user.id, "force_join_toggle", str(enabled)))
    await query.answer("عضویت اجباری فعال شد" if enabled else "عضویت اجباری خاموش شد", show_alert=True)
    await force_join_panel(update, context, answer_query=False)


async def force_join_link_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CHANNEL_MANAGEMENT):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    await edit(
        query,
        "🔗 لینک عمومی یا خصوصی عضویت کانال را ارسال کنید.\n"
        "نمونه: <code>https://t.me/VordexFX</code> یا <code>https://t.me/+InviteHash</code>",
        back("force_join_panel"),
    )
    return FORCE_JOIN_LINK_INPUT


async def force_join_link_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CHANNEL_MANAGEMENT):
        return ConversationHandler.END
    try:
        link = normalize_invite_link(update.effective_message.text or "")
        row = with_db(
            lambda db: set_force_join(
                db,
                invite_link=link,
                channel_id=SETTINGS.public_channel_id,
                public_channel_id=SETTINGS.public_channel_id,
                private_channel_id=SETTINGS.private_channel_id,
            )
        )
        with_db(lambda db: audit(db, update.effective_user.id, "force_join_link", link))
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return FORCE_JOIN_LINK_INPUT
    await reply(update, f"✅ لینک عضویت ذخیره شد:\n<code>{esc(row['invite_link'])}</code>", back("force_join_panel"))
    return ConversationHandler.END


async def force_join_test(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_CHANNEL_MANAGEMENT):
        return
    query = update.callback_query
    snapshot = await _channel_runtime_snapshot(context.bot, "public", SETTINGS.public_channel_id)
    if snapshot.get("healthy"):
        await query.answer("دسترسی ربات به کانال صحیح است ✅", show_alert=True)
    else:
        await query.answer("ربات ادمین کانال نیست یا دسترسی کافی ندارد ❌", show_alert=True)


async def scheduled_signal_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    due = due_scheduled_signals(load_db(), limit=5)
    for item in due:
        schedule_id = int(item.get("id", 0) or 0)

        def claim(db: dict[str, Any], sid: int = schedule_id) -> dict[str, Any] | None:
            current = next(
                (row for row in db.get("scheduled_signals", []) if isinstance(row, dict) and int(row.get("id", 0) or 0) == sid),
                None,
            )
            if not current or current.get("status") not in {"pending", "failed"}:
                return None
            if current.get("status") == "failed" and int(current.get("attempts", 0) or 0) >= 3:
                return None
            return update_scheduled_signal(db, sid, status="processing")

        claimed = with_db(claim)
        if not claimed:
            continue
        try:
            record, errors = await _publish_signal_payload(
                context.bot,
                dict(claimed.get("payload") or {}),
                str(claimed.get("target") or "public"),
                str(claimed.get("admin_id") or "scheduled"),
                scheduled_id=schedule_id,
            )
            if not record.get("delivered_channels"):
                raise RuntimeError("ارسال زمان‌بندی‌شده به هیچ کانالی تحویل نشد")
            sent_signal_id = int(record["id"])
            with_db(
                lambda db, sid=schedule_id, signal_id=sent_signal_id: update_scheduled_signal(
                    db, sid, status="sent", signal_id=signal_id
                )
            )
            admin_id = str(claimed.get("admin_id") or "")
            if admin_id.isdigit():
                try:
                    suffix = f"\n⚠️ خطاها: {', '.join(errors)}" if errors else ""
                    await _telegram_request_with_button_fallback(context.bot.send_message, 
                        int(admin_id),
                        f"✅ سیگنال زمان‌بندی‌شده Q-{schedule_id} با شماره #{record['id']} منتشر شد.{suffix}",
                    )
                except TelegramError:
                    logger.info("Could not notify scheduling admin %s", admin_id)
        except Exception as error:
            logger.exception("Scheduled signal Q-%s failed", schedule_id)
            error_text = str(error)

            def fail(
                db: dict[str, Any], sid: int = schedule_id, detail: str = error_text
            ) -> dict[str, Any]:
                row = update_scheduled_signal(db, sid, status="failed", error=detail)
                row["run_at"] = utc_iso(utc_now() + timedelta(minutes=5))
                return row

            failed = with_db(fail)
            if int(failed.get("attempts", 0) or 0) >= 3:
                admin_id = str(failed.get("admin_id") or "")
                if admin_id.isdigit():
                    try:
                        await _telegram_request_with_button_fallback(context.bot.send_message, int(admin_id), f"❌ انتشار زمان‌بندی Q-{schedule_id} پس از ۳ تلاش ناموفق ماند.")
                    except TelegramError:
                        pass


# ───────────────────── CRM, automation, shifts and backups ───────────────────
def _crm_view_payload(uid: str) -> tuple[str, list[list[InlineKeyboardButton]]]:
    db = load_db()
    user = db.get("users", {}).get(str(uid), {})
    summary = with_db(lambda database: crm_summary(database, uid))
    profile = summary["profile"]
    tags = "، ".join(profile.get("tags", [])) or "بدون برچسب"
    notes = profile.get("notes", [])
    last_notes = "\n".join(
        f"• {esc(item.get('text'))} — <code>{esc(item.get('admin_id'))}</code>"
        for item in notes[-5:]
        if isinstance(item, dict)
    ) or "یادداشتی ثبت نشده است."
    text = (
        _admin_user_profile_text(db, uid, user)
        + "\n\n🗂 <b>CRM کامل</b>\n"
        + f"🏷 برچسب‌ها: {esc(tags)}\n"
        + f"📌 وضعیت: <b>{esc(profile.get('status', 'normal'))}</b>\n"
        + f"🧩 گروه اصلی: <b>{esc(summary.get('primary_category_label') or 'دسته‌بندی‌نشده')}</b>\n"
        + f"🏷 گروه‌های خودکار: {esc('، '.join(summary.get('segment_labels', [])) or 'ندارد')}\n"
        + f"👮 مسئول پیگیری: <code>{esc(profile.get('assigned_admin') or '-')}</code>\n"
        + f"⏰ زمان پیگیری: {display_dt(profile.get('follow_up_at')) if profile.get('follow_up_at') else '-'}\n"
        + f"💰 خرید VIP: <b>{summary['vip_approved']}</b> تأیید | <b>{summary['vip_spend']:,}</b> تومان\n"
        + f"🎓 آموزش پولی: <b>{summary['education_orders']}</b> سفارش | <b>{summary['education_spend']:,}</b> تومان\n"
        + f"🎫 تیکت: <b>{summary['tickets']}</b> | باز: <b>{summary['open_tickets']}</b>\n"
        + f"👥 معرفی موفق: <b>{summary['referrals']}</b>\n"
        + f"🎁 جوایز: <b>{summary['rewards']}</b>\n\n"
        + f"📝 <b>آخرین یادداشت‌ها</b>\n{last_notes}"
    )
    rows = [
        [
            InlineKeyboardButton("📝 یادداشت", callback_data="crm_note"),
            InlineKeyboardButton("🏷 برچسب", callback_data="crm_tag"),
        ],
        [
            InlineKeyboardButton("⏰ تعیین پیگیری", callback_data="crm_followup"),
            InlineKeyboardButton("✅ بستن پیگیری", callback_data="crm_followup_clear"),
        ],
        [
            InlineKeyboardButton("📦 سفارش‌های VIP", callback_data=f"crm_orders:{uid}"),
            InlineKeyboardButton("🎓 خرید آموزش", callback_data=f"crm_edu:{uid}"),
        ],
        [InlineKeyboardButton("🧩 تقسیم مشتریان", callback_data="a_crm_segments"), InlineKeyboardButton("🔎 کاربر دیگر", callback_data="a_crm")],
        [InlineKeyboardButton("↩️ کاربران و CRM", callback_data="admin_cat:users")],
    ]
    return text, rows


async def crm_open(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_CRM):
        return
    query = update.callback_query
    await query.answer()
    uid = query.data.split(":", 1)[1]
    if uid not in load_db().get("users", {}):
        await query.answer("کاربر پیدا نشد", show_alert=True)
        return
    context.user_data["admin_user_uid"] = uid
    text, rows = _crm_view_payload(uid)
    await edit(query, text, rows)


async def crm_note_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CRM):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    if not context.user_data.get("admin_user_uid"):
        await query.answer("ابتدا کاربر را انتخاب کنید", show_alert=True)
        return ConversationHandler.END
    await edit(query, "📝 یادداشت داخلی CRM را وارد کنید:", back("a_crm"))
    return CRM_NOTE_INPUT


async def crm_note_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CRM):
        return ConversationHandler.END
    uid = context.user_data.get("admin_user_uid")
    try:
        with_db(lambda db: add_crm_note(db, uid, update.effective_user.id, update.effective_message.text or ""))
        with_db(lambda db: audit(db, update.effective_user.id, "crm_note", str(uid)))
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return CRM_NOTE_INPUT
    text, rows = _crm_view_payload(str(uid))
    await reply(update, "✅ یادداشت ثبت شد.\n\n" + text, rows)
    return ConversationHandler.END


async def crm_tag_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CRM):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    if not context.user_data.get("admin_user_uid"):
        await query.answer("ابتدا کاربر را انتخاب کنید", show_alert=True)
        return ConversationHandler.END
    await edit(query, "🏷 نام برچسب را بنویسید. اگر قبلاً وجود داشته باشد حذف می‌شود:", back("a_crm"))
    return CRM_TAG_INPUT


async def crm_tag_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CRM):
        return ConversationHandler.END
    uid = context.user_data.get("admin_user_uid")
    try:
        profile = with_db(lambda db: toggle_crm_tag(db, uid, update.effective_message.text or ""))
        with_db(lambda db: audit(db, update.effective_user.id, "crm_tag", str(uid)))
    except ValueError as exc:
        await reply(update, f"❌ {esc(exc)}")
        return CRM_TAG_INPUT
    await reply(
        update,
        "✅ برچسب‌ها بروزرسانی شد: " + esc("، ".join(profile.get("tags", [])) or "بدون برچسب"),
        [[InlineKeyboardButton("🔙 CRM کاربر", callback_data=f"crm_open:{uid}")]],
    )
    return ConversationHandler.END


async def crm_followup_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CRM):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    if not context.user_data.get("admin_user_uid"):
        await query.answer("ابتدا کاربر را انتخاب کنید", show_alert=True)
        return ConversationHandler.END
    await edit(
        query,
        "⏰ زمان پیگیری را به شکل زیر وارد کنید:\n<code>2026-07-01 14:30</code>\nزمان بر اساس منطقه زمانی سرور ثبت می‌شود.",
        back("a_crm"),
    )
    return CRM_FOLLOWUP_INPUT


async def crm_followup_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_CRM):
        return ConversationHandler.END
    from datetime import datetime
    from zoneinfo import ZoneInfo

    uid = context.user_data.get("admin_user_uid")
    raw = (update.effective_message.text or "").strip()
    try:
        local_dt = datetime.strptime(raw, "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(SETTINGS.timezone))
        profile = with_db(lambda db: set_crm_follow_up(db, uid, update.effective_user.id, utc_iso(local_dt)))
        with_db(lambda db: audit(db, update.effective_user.id, "crm_followup", f"{uid}:{profile.get('follow_up_at')}"))
    except (ValueError, TypeError) as exc:
        await reply(update, f"❌ زمان نامعتبر است: {esc(exc)}")
        return CRM_FOLLOWUP_INPUT
    await reply(
        update,
        f"✅ پیگیری برای {display_dt(profile.get('follow_up_at'))} ثبت شد.",
        [[InlineKeyboardButton("🔙 CRM کاربر", callback_data=f"crm_open:{uid}")]],
    )
    return ConversationHandler.END


async def crm_followup_clear(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_CRM):
        return
    query = update.callback_query
    await query.answer()
    uid = context.user_data.get("admin_user_uid")
    if not uid:
        await query.answer("ابتدا کاربر را انتخاب کنید", show_alert=True)
        return
    with_db(lambda db: set_crm_follow_up(db, uid, query.from_user.id, None))
    with_db(lambda db: audit(db, query.from_user.id, "crm_followup_clear", str(uid)))
    text, rows = _crm_view_payload(str(uid))
    await edit(query, "✅ پیگیری بسته شد.\n\n" + text, rows)


async def crm_orders(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_CRM):
        return
    query = update.callback_query
    await query.answer()
    uid = query.data.split(":", 1)[1]
    orders = [row for row in reversed(load_db().get("vip_orders", [])) if str(row.get("user_id")) == uid][:20]
    lines = [f"📦 <b>سفارش‌های VIP کاربر {uid}</b>", ""]
    for row in orders:
        lines.append(
            f"• <code>{esc(row.get('order_id'))}</code> | {int(row.get('price', 0)):,} تومان | "
            f"{esc(row.get('status'))} | {display_dt(row.get('created_at'))}"
        )
    if not orders:
        lines.append("سفارشی ثبت نشده است.")
    await edit(query, "\n".join(lines), [[InlineKeyboardButton("🔙 CRM", callback_data=f"crm_open:{uid}")]])


async def crm_education_orders(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_CRM):
        return
    query = update.callback_query
    await query.answer()
    uid = query.data.split(":", 1)[1]
    orders = [row for row in reversed(load_db().get("education_orders", [])) if str(row.get("user_id")) == uid][:20]
    lines = [f"🎓 <b>خریدهای آموزش کاربر {uid}</b>", ""]
    for row in orders:
        lines.append(
            f"• <code>{esc(row.get('order_id'))}</code> | {esc(row.get('lesson_title'))} | "
            f"{int(row.get('price', 0)):,} تومان | {esc(row.get('status'))}"
        )
    if not orders:
        lines.append("خرید آموزشی ثبت نشده است.")
    await edit(query, "\n".join(lines), [[InlineKeyboardButton("🔙 CRM", callback_data=f"crm_open:{uid}")]])


def _automation_panel_text(settings: dict[str, Any]) -> str:
    def icon(value: Any) -> str:
        return "✅" if value else "❌"
    return (
        "🤖 <b>اتوماسیون مدیریتی</b>\n\n"
        f"کل سیستم: {icon(settings.get('enabled'))}\n"
        f"یادآوری تمدید: {icon(settings.get('vip_reminders_enabled'))} | روزها: <code>{','.join(map(str, settings.get('vip_reminder_days', [])))}</code>\n"
        f"هدیه تمدید: <b>{int(settings.get('renewal_discount_percent', 0))}٪</b> | اعتبار کد: <b>{int(settings.get('renewal_code_expiry_days', 7))} روز</b>\n"
        f"پاداش تمدید زودهنگام: <b>{int(settings.get('early_renewal_bonus_days', 0))} روز</b>\n"
        f"کاربر غیرفعال: {icon(settings.get('inactive_enabled'))} | بعد از <b>{int(settings.get('inactive_days', 30))} روز</b> | کد <b>{int(settings.get('inactive_discount_percent', 0))}٪</b>\n"
        f"پرداخت معلق: {icon(settings.get('pending_payment_enabled'))} | هشدار بعد از <b>{int(settings.get('pending_payment_hours', 3))} ساعت</b>\n"
        f"امتیاز بالا: {icon(settings.get('high_points_enabled'))} | آستانه <b>{int(settings.get('high_points_threshold', 1000))}</b> | کد <b>{int(settings.get('high_points_discount_percent', 0))}٪</b>"
    )


def _automation_rows() -> list[list[InlineKeyboardButton]]:
    return [
        [
            InlineKeyboardButton("روشن/خاموش کل", callback_data="auto_toggle:enabled"),
            InlineKeyboardButton("روشن/خاموش تمدید", callback_data="auto_toggle:vip_reminders_enabled"),
        ],
        [
            InlineKeyboardButton("📅 روزهای یادآوری", callback_data="auto_set:vip_reminder_days"),
            InlineKeyboardButton("🎟 درصد هدیه", callback_data="auto_set:renewal_discount_percent"),
        ],
        [
            InlineKeyboardButton("⏳ اعتبار کد", callback_data="auto_set:renewal_code_expiry_days"),
            InlineKeyboardButton("➕ روز هدیه تمدید", callback_data="auto_set:early_renewal_bonus_days"),
        ],
        [
            InlineKeyboardButton("غیرفعال روشن/خاموش", callback_data="auto_toggle:inactive_enabled"),
            InlineKeyboardButton("روز غیرفعالی", callback_data="auto_set:inactive_days"),
        ],
        [
            InlineKeyboardButton("درصد بازگشت", callback_data="auto_set:inactive_discount_percent"),
            InlineKeyboardButton("پرداخت معلق روشن/خاموش", callback_data="auto_toggle:pending_payment_enabled"),
        ],
        [InlineKeyboardButton("ساعت هشدار پرداخت", callback_data="auto_set:pending_payment_hours")],
        [
            InlineKeyboardButton("امتیاز بالا روشن/خاموش", callback_data="auto_toggle:high_points_enabled"),
            InlineKeyboardButton("آستانه امتیاز", callback_data="auto_set:high_points_threshold"),
        ],
        [InlineKeyboardButton("درصد هدیه امتیاز", callback_data="auto_set:high_points_discount_percent")],
        back("admin_home")[0],
    ]


async def a_automations(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_AUTOMATIONS):
        return
    query = update.callback_query
    await query.answer()
    settings = with_db(automation_settings)
    await edit(query, _automation_panel_text(settings), _automation_rows())


async def a_renewals(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_RENEWALS):
        return
    query = update.callback_query
    await query.answer()
    settings = with_db(automation_settings)
    active = sum(1 for uid in load_db().get("vip_users", {}) if is_vip(load_db(), uid))
    text = (
        "♻️ <b>تمدید هوشمند VIP</b>\n\n"
        f"VIP فعال: <b>{active}</b>\n"
        f"روزهای یادآوری: <code>{','.join(map(str, settings.get('vip_reminder_days', [])))}</code>\n"
        f"کد هدیه: <b>{int(settings.get('renewal_discount_percent', 0))}٪</b>\n"
        f"اعتبار کد: <b>{int(settings.get('renewal_code_expiry_days', 7))} روز</b>\n"
        f"پاداش تمدید پیش از انقضا: <b>{int(settings.get('early_renewal_bonus_days', 0))} روز</b>"
    )
    rows = [
        [InlineKeyboardButton("📅 روزهای یادآوری", callback_data="auto_set:vip_reminder_days")],
        [InlineKeyboardButton("🎟 درصد کد هدیه", callback_data="auto_set:renewal_discount_percent")],
        [InlineKeyboardButton("⏳ اعتبار کد", callback_data="auto_set:renewal_code_expiry_days")],
        [InlineKeyboardButton("➕ روز هدیه", callback_data="auto_set:early_renewal_bonus_days")],
        [InlineKeyboardButton("📤 اجرای آزمایشی اکنون", callback_data="renewal_run_now")],
        back("admin_home")[0],
    ]
    await edit(query, text, rows)


async def automation_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    if not _has_any_admin_permission(user_id, PERMISSION_AUTOMATIONS, PERMISSION_RENEWALS):
        await require_admin(update, PERMISSION_AUTOMATIONS)
        return
    query = update.callback_query
    await query.answer()
    key = query.data.split(":", 1)[1]
    current = bool(automation_settings(load_db()).get(key))
    settings = with_db(lambda db: update_automation_setting(db, key, not current))
    with_db(lambda db: audit(db, query.from_user.id, "automation_toggle", f"{key}:{not current}"))
    await edit(query, _automation_panel_text(settings), _automation_rows())


async def automation_setting_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not _has_any_admin_permission(update.effective_user.id, PERMISSION_AUTOMATIONS, PERMISSION_RENEWALS):
        await require_admin(update, PERMISSION_AUTOMATIONS)
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    key = query.data.split(":", 1)[1]
    context.user_data["automation_setting_key"] = key
    prompts = {
        "vip_reminder_days": "روزهای یادآوری را با کاما وارد کنید؛ مثال: <code>7,3,1,0</code>",
        "renewal_discount_percent": "درصد کد هدیه تمدید را بین ۰ تا ۱۰۰ وارد کنید:",
        "renewal_code_expiry_days": "مدت اعتبار کد هدیه را به روز وارد کنید:",
        "early_renewal_bonus_days": "تعداد روز هدیه تمدید زودهنگام را وارد کنید:",
        "inactive_days": "پس از چند روز عدم فعالیت پیام بازگشت ارسال شود؟",
        "inactive_discount_percent": "درصد کد بازگشت را وارد کنید:",
        "pending_payment_hours": "چند ساعت بعد از پرداخت معلق به ادمین هشدار داده شود؟",
        "high_points_threshold": "آستانه امتیاز را وارد کنید:",
        "high_points_discount_percent": "درصد هدیه امتیاز بالا را وارد کنید:",
    }
    await edit(query, prompts.get(key, "مقدار جدید را وارد کنید:"), back("a_automations"))
    return AUTOMATION_SETTING_INPUT


async def automation_setting_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not _has_any_admin_permission(update.effective_user.id, PERMISSION_AUTOMATIONS, PERMISSION_RENEWALS):
        await require_admin(update, PERMISSION_AUTOMATIONS)
        return ConversationHandler.END
    key = context.user_data.get("automation_setting_key")
    raw = (update.effective_message.text or "").strip()
    try:
        value: Any = [int(part.strip()) for part in raw.split(",") if part.strip()] if key == "vip_reminder_days" else int(raw.replace(",", ""))
        settings = with_db(lambda db: update_automation_setting(db, key, value))
        with_db(lambda db: audit(db, update.effective_user.id, "automation_setting", f"{key}:{value}"))
    except (ValueError, TypeError) as exc:
        await reply(update, f"❌ {esc(exc)}")
        return AUTOMATION_SETTING_INPUT
    context.user_data.pop("automation_setting_key", None)
    await reply(update, "✅ تنظیم ذخیره شد.\n\n" + _automation_panel_text(settings), _automation_rows())
    return ConversationHandler.END


async def _run_automation_cycle(context: ContextTypes.DEFAULT_TYPE) -> dict[str, int]:
    counts = {"renewal": 0, "inactive": 0, "pending": 0, "followup": 0, "high_points": 0}
    settings = with_db(automation_settings)
    if not settings.get("enabled"):
        return counts
    events = with_db(renewal_events)
    for event in events:
        existing_code = str(event.get("code") or "")
        code_item = load_db().get("discount_codes", {}).get(existing_code) if existing_code else None
        percent = int(settings.get("renewal_discount_percent", 0) or 0)
        try:
            if percent > 0 and not code_item:
                code_item = with_db(
                    lambda db, uid=event["user_id"], pct=percent: issue_custom_discount(
                        db,
                        uid,
                        pct,
                        expires_days=int(settings.get("renewal_code_expiry_days", 7) or 7),
                        source="smart_renewal",
                    )
                )
            if code_item:
                issued_code = str(code_item.get("code") or "")
                with_db(
                    lambda db, ev=event, code=issued_code: db.get("vip_users", {})
                    .get(str(ev["user_id"]), {})
                    .setdefault("renewal_reminders", {})
                    .setdefault(ev["key"], {})
                    .update({"code": code})
                )
            days_left = int(event["days_left"])
            deadline = "امروز" if days_left == 0 else f"{days_left} روز دیگر"
            code_text = f"\n🎟 کد هدیه {percent}٪: <code>{code_item['code']}</code>" if code_item else ""
            await _telegram_request_with_button_fallback(context.bot.send_message, 
                event["user_id"],
                "♻️ <b>یادآوری تمدید اشتراک</b>\n"
                f"اشتراک شما {deadline} منقضی می‌شود. برای جلوگیری از قطع دسترسی تمدید کنید.{code_text}",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("💎 تمدید اشتراک", callback_data="u_vip")]]),
            )
            with_db(
                lambda db, ev=event, code=code_item: mark_renewal_event(
                    db, ev["user_id"], ev["key"], success=True, code=(code or {}).get("code", "")
                )
            )
            counts["renewal"] += 1
        except TelegramError as exc:
            with_db(
                lambda db, ev=event, error=exc.__class__.__name__, code=code_item: mark_renewal_event(
                    db, ev["user_id"], ev["key"], success=False, code=(code or {}).get("code", ""), error=error
                )
            )
    inactive = with_db(inactive_automation_events)
    for event in inactive:
        try:
            percent = int(settings.get("inactive_discount_percent", 0) or 0)
            item = None
            if percent > 0:
                item = with_db(
                    lambda db, uid=event["user_id"], pct=percent: issue_custom_discount(
                        db, uid, pct, expires_days=7, source="inactive_return"
                    )
                )
            code_text = f"\n🎟 کد بازگشت {percent}٪: <code>{item['code']}</code>" if item else ""
            await _telegram_request_with_button_fallback(context.bot.send_message, 
                event["user_id"],
                f"👋 مدتی است از ربات استفاده نکرده‌اید. امکانات و آموزش‌های جدید منتظر شماست.{code_text}",
                parse_mode=ParseMode.HTML,
            )
            with_db(lambda db, key=event["key"]: mark_automation_log(db, key, success=True))
            counts["inactive"] += 1
        except TelegramError as exc:
            with_db(lambda db, key=event["key"], error=exc.__class__.__name__: mark_automation_log(db, key, success=False, detail=error))
    if settings.get("high_points_enabled"):
        threshold = int(settings.get("high_points_threshold", 1000) or 1000)
        percent = int(settings.get("high_points_discount_percent", 0) or 0)
        for uid, points in load_db().get("user_points", {}).items():
            if int(points or 0) < threshold:
                continue
            key = f"high_points:{uid}:{threshold}"
            log_row = load_db().get("automation_log", {}).get(key, {})
            if isinstance(log_row, dict) and log_row.get("status") in {"pending", "sent"}:
                continue
            existing_code = str(log_row.get("code") or "") if isinstance(log_row, dict) else ""
            item = load_db().get("discount_codes", {}).get(existing_code) if existing_code else None
            with_db(
                lambda db, event_key=key, old_code=existing_code: db.setdefault("automation_log", {}).update(
                    {event_key: {"status": "pending", "created_at": utc_iso(), "code": old_code}}
                )
            )
            try:
                if percent > 0 and not item:
                    item = with_db(
                        lambda db, user_id=uid, pct=percent: issue_custom_discount(
                            db, user_id, pct, expires_days=7, source="high_points"
                        )
                    )
                code_text = f"\n🎟 کد هدیه {percent}٪: <code>{item['code']}</code>" if item else ""
                await _telegram_request_with_button_fallback(context.bot.send_message, 
                    int(uid),
                    f"🏆 امتیاز شما به {int(points):,} رسیده است؛ تبریک!{code_text}",
                    parse_mode=ParseMode.HTML,
                )
                issued_code = (item or {}).get("code", "")
                with_db(
                    lambda db, event_key=key, code=issued_code: db.setdefault(
                        "automation_log", {}
                    ).setdefault(event_key, {}).update(
                        {"status": "sent", "updated_at": utc_iso(), "code": code}
                    )
                )
                counts["high_points"] += 1
            except TelegramError as exc:
                issued_code = (item or {}).get("code", "")
                error_name = exc.__class__.__name__
                with_db(
                    lambda db, event_key=key, code=issued_code, error=error_name: db.setdefault(
                        "automation_log", {}
                    ).setdefault(event_key, {}).update(
                        {"status": "failed", "updated_at": utc_iso(), "code": code, "detail": error}
                    )
                )
    now = utc_now()
    if settings.get("pending_payment_enabled"):
        threshold = int(settings.get("pending_payment_hours", 3) or 3)
        for order in load_db().get("vip_orders", []):
            if not isinstance(order, dict) or order.get("status") != "pending" or order.get("automation_pending_alert_at"):
                continue
            created = parse_dt(order.get("created_at"))
            if created is None or now - created < timedelta(hours=threshold):
                continue
            delivered = False
            for admin_id in _admin_ids_for_permission(PERMISSION_PAYMENTS):
                try:
                    await _telegram_request_with_button_fallback(context.bot.send_message, 
                        admin_id,
                        f"⏰ پرداخت <code>{esc(order.get('order_id'))}</code> بیش از {threshold} ساعت در انتظار بررسی است.",
                        parse_mode=ParseMode.HTML,
                    )
                    delivered = True
                except TelegramError:
                    pass
            if delivered:
                order_id = order.get("order_id")
                with_db(
                    lambda db, oid=order_id: next(
                        (
                            row.update({"automation_pending_alert_at": utc_iso()})
                            for row in db.get("vip_orders", [])
                            if row.get("order_id") == oid
                        ),
                        None,
                    )
                )
                counts["pending"] += 1
    for uid, profile in load_db().get("crm_profiles", {}).items():
        if not isinstance(profile, dict) or profile.get("follow_up_notified_at"):
            continue
        due = parse_dt(profile.get("follow_up_at"))
        if due is None or due > now:
            continue
        admin_id = profile.get("assigned_admin")
        if not admin_id:
            continue
        try:
            await _telegram_request_with_button_fallback(context.bot.send_message, 
                int(admin_id),
                f"⏰ زمان پیگیری CRM کاربر <code>{uid}</code> رسیده است.",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("بازکردن CRM", callback_data=f"crm_open:{uid}")]]),
            )
            with_db(lambda db, user_id=uid: db["crm_profiles"][user_id].update({"follow_up_notified_at": utc_iso()}))
            counts["followup"] += 1
        except TelegramError:
            pass
    return counts


async def automation_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        await _run_automation_cycle(context)
    except Exception:
        logger.exception("Automation cycle failed")


async def renewal_run_now(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_RENEWALS):
        return
    query = update.callback_query
    await query.answer("در حال اجرا…")
    counts = await _run_automation_cycle(context)
    await edit(
        query,
        "✅ اجرای اتوماسیون تمام شد.\n"
        f"یادآوری تمدید: <b>{counts['renewal']}</b>\n"
        f"بازگشت کاربران: <b>{counts['inactive']}</b>\n"
        f"پرداخت معلق: <b>{counts['pending']}</b>\n"
        f"پیگیری CRM: <b>{counts['followup']}</b>\n"
        f"هدیه امتیاز بالا: <b>{counts['high_points']}</b>",
        back("a_renewals"),
    )


async def a_shifts(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_ADMIN_SHIFTS):
        return
    query = update.callback_query
    await query.answer()
    db = load_db()
    admin_ids = sorted({*map(int, SETTINGS.admin_ids), *[int(uid) for uid in delegated_admins(db)]})
    rows = []
    lines = ["🕒 <b>شیفت ادمین‌ها</b>", "روزها: ۰ دوشنبه تا ۶ یکشنبه", ""]
    today = utc_now().date()
    for admin_id in admin_ids:
        shift = db.get("admin_shifts", {}).get(str(admin_id))
        actions_today = sum(
            1
            for item in db.get("admin_logs", [])
            if isinstance(item, dict)
            and str(item.get("admin_id")) == str(admin_id)
            and (parse_dt(item.get("created_at")) or utc_now()).date() == today
        )
        on_shift = is_admin_on_shift(db, admin_id)
        if shift:
            status = "فعال" if shift.get("enabled", True) else "غیرفعال"
            lines.append(
                f"• <code>{admin_id}</code> | {status} | {'🟢 داخل شیفت' if on_shift else '🔴 خارج شیفت'} | "
                f"{','.join(map(str, shift.get('days', [])))} | {shift.get('start')} تا {shift.get('end')} | "
                f"عملیات امروز: <b>{actions_today}</b>"
            )
        else:
            lines.append(f"• <code>{admin_id}</code> | بدون محدودیت شیفت | عملیات امروز: <b>{actions_today}</b>")
        rows.append([InlineKeyboardButton(f"تنظیم {admin_id}", callback_data=f"shift_set:{admin_id}")])
        if shift:
            rows[-1].append(InlineKeyboardButton("روشن/خاموش", callback_data=f"shift_toggle:{admin_id}"))
    rows += back("admin_home")
    await edit(query, "\n".join(lines), rows)


async def shift_set_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_ADMIN_SHIFTS):
        return ConversationHandler.END
    query = update.callback_query
    await query.answer()
    admin_id = query.data.split(":", 1)[1]
    context.user_data["shift_admin_id"] = admin_id
    await edit(
        query,
        "شیفت را با قالب زیر وارد کنید:\n<code>روزها | شروع | پایان</code>\n"
        "مثال: <code>0,1,2,3,4 | 09:00 | 18:00</code>\n"
        "روزها از ۰ دوشنبه تا ۶ یکشنبه است.",
        back("a_shifts"),
    )
    return ADMIN_SHIFT_INPUT


async def shift_set_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await require_admin(update, PERMISSION_ADMIN_SHIFTS):
        return ConversationHandler.END
    parts = [part.strip() for part in (update.effective_message.text or "").split("|")]
    if len(parts) != 3:
        await reply(update, "❌ قالب صحیح نیست.")
        return ADMIN_SHIFT_INPUT
    try:
        days = [int(value.strip()) for value in parts[0].split(",") if value.strip()]
        admin_id = context.user_data["shift_admin_id"]
        row = with_db(
            lambda db: set_admin_shift(
                db, admin_id, days, parts[1], parts[2], SETTINGS.timezone, update.effective_user.id
            )
        )
        with_db(lambda db: audit(db, update.effective_user.id, "admin_shift_set", str(admin_id)))
    except (ValueError, KeyError) as exc:
        await reply(update, f"❌ {esc(exc)}")
        return ADMIN_SHIFT_INPUT
    context.user_data.pop("shift_admin_id", None)
    await reply(
        update,
        f"✅ شیفت ادمین <code>{row['admin_id']}</code> ثبت شد: {row['start']} تا {row['end']}",
        back("a_shifts"),
    )
    return ConversationHandler.END


async def shift_toggle_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_ADMIN_SHIFTS):
        return
    query = update.callback_query
    await query.answer()
    admin_id = query.data.split(":", 1)[1]
    try:
        row = with_db(lambda db: toggle_admin_shift(db, admin_id))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await query.answer("شیفت فعال شد" if row.get("enabled") else "شیفت غیرفعال شد", show_alert=True)
    await a_shifts(update, context)


def _backup_index_path(index: int) -> Path:
    backups = list_payload_backups(SETTINGS.backup_dir, limit=30)
    if index < 0 or index >= len(backups):
        raise ValueError("بکاپ پیدا نشد")
    return backups[index]


def _backup_control_state() -> dict[str, Any]:
    return control_module_state(load_db(), "backup")


async def a_backups(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_BACKUPS):
        return
    query = update.callback_query
    await query.answer()
    state = _backup_control_state()
    backups = list_payload_backups(SETTINGS.backup_dir, limit=10)
    encryption_ready = bool(SETTINGS.backup_encryption_key)
    rows = [[InlineKeyboardButton("➕ ساخت بکاپ فوری", callback_data="backup_create")]]
    if backups:
        rows.append([InlineKeyboardButton("🧪 بررسی سلامت همه", callback_data="backup_verify_all")])
    rows.append([InlineKeyboardButton("🧹 پاک‌سازی نسخه‌های قدیمی", callback_data="backup_prune")])
    lines = [
        "💾 <b>بکاپ و بازیابی امن</b>",
        f"وضعیت ماژول: <b>{'فعال' if state.get('enabled', True) else 'غیرفعال'}</b>",
        f"رمزگذاری اجباری: <b>{'بله' if state.get('encrypted', True) else 'خیر'}</b>",
        f"کلید رمزگذاری سرور: <b>{'تنظیم شده' if encryption_ready else 'تنظیم نشده'}</b>",
        f"تعداد بکاپ قابل نمایش: <b>{len(backups)}</b>",
        "",
    ]
    for index, path in enumerate(backups):
        meta = backup_metadata(path)
        size_kb = path.stat().st_size / 1024
        encrypted = bool(meta.get("encrypted") or path.name.endswith(".enc"))
        lines.append(
            f"{index + 1}. {'🔐' if encrypted else '⚠️'} <code>{esc(path.name)}</code> — {size_kb:.1f} KB"
        )
        rows.append(
            [
                InlineKeyboardButton(f"📥 دریافت #{index + 1}", callback_data=f"backup_get:{index}"),
                InlineKeyboardButton(f"🧪 تست #{index + 1}", callback_data=f"backup_verify:{index}"),
                InlineKeyboardButton(f"♻️ بازیابی #{index + 1}", callback_data=f"backup_restore:{index}"),
            ]
        )
    rows += back("admin_home")
    await edit(query, "\n".join(lines), rows)


async def backup_create_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_BACKUPS):
        return
    query = update.callback_query
    state = _backup_control_state()
    if not state.get("enabled", True):
        await query.answer("ماژول بکاپ از مرکز کنترل غیرفعال است", show_alert=True)
        return
    if state.get("encrypted", True) and not SETTINGS.backup_encryption_key:
        await query.answer("BACKUP_ENCRYPTION_KEY روی سرور تنظیم نشده است", show_alert=True)
        return
    await query.answer("در حال ساخت بکاپ امن…")
    key = SETTINGS.backup_encryption_key if state.get("encrypted", True) else ""
    path = create_payload_backup(load_db(), SETTINGS.backup_dir, encryption_key=key)
    verify = verify_payload_backup(path, SETTINGS.backup_dir, encryption_key=key)
    keep = max(1, int(state.get("keep_daily", 14) or 14) + int(state.get("keep_weekly", 8) or 0) + int(state.get("keep_monthly", 12) or 0))
    removed = prune_operational_backups(SETTINGS.backup_dir, keep=keep)
    with_db(lambda db: audit(db, query.from_user.id, "backup_create_secure", f"{path.name};pruned={removed}"))
    caption = (
        f"✅ بکاپ ساخته و تست شد: {path.name}\n"
        f"Schema: {verify.get('schema_version')} | Users: {verify.get('user_count')} | Signals: {verify.get('signal_count')}"
    )
    with path.open("rb") as handle:
        await context.bot.send_document(query.from_user.id, handle, caption=caption)
    await a_backups(update, context)


async def backup_get_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_BACKUPS):
        return
    query = update.callback_query
    try:
        path = _backup_index_path(int(query.data.split(":", 1)[1]))
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await query.answer()
    meta = backup_metadata(path)
    with path.open("rb") as handle:
        await context.bot.send_document(
            query.from_user.id,
            handle,
            caption=(
                f"💾 {path.name}\n"
                f"Encrypted: {'yes' if meta.get('encrypted') else 'no'}\n"
                f"SHA-256: {str(meta.get('sha256') or '')[:24]}…"
            ),
        )


async def backup_verify_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_BACKUPS):
        return
    query = update.callback_query
    try:
        path = _backup_index_path(int(query.data.split(":", 1)[1]))
        result = verify_payload_backup(
            path,
            SETTINGS.backup_dir,
            encryption_key=SETTINGS.backup_encryption_key,
        )
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    with_db(lambda db: audit(db, query.from_user.id, "backup_verify", path.name))
    await query.answer("بکاپ سالم است", show_alert=True)
    await edit(
        query,
        "🧪 <b>نتیجه بررسی بکاپ</b>\n\n"
        f"فایل: <code>{esc(path.name)}</code>\n"
        f"Schema: <b>{esc(result.get('schema_version'))}</b>\n"
        f"کاربران: <b>{result.get('user_count')}</b>\n"
        f"سیگنال‌ها: <b>{result.get('signal_count')}</b>\n"
        f"رمزگذاری: <b>{'بله' if result.get('encrypted') else 'خیر'}</b>\n"
        "وضعیت: ✅ سالم و قابل بازیابی",
        back("a_backups"),
    )


async def backup_verify_all_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_BACKUPS):
        return
    query = update.callback_query
    await query.answer("در حال بررسی…")
    healthy = 0
    failed: list[str] = []
    for path in list_payload_backups(SETTINGS.backup_dir, limit=30):
        try:
            verify_payload_backup(path, SETTINGS.backup_dir, encryption_key=SETTINGS.backup_encryption_key)
            healthy += 1
        except ValueError:
            failed.append(path.name)
    with_db(lambda db: audit(db, query.from_user.id, "backup_verify_all", f"healthy={healthy};failed={len(failed)}"))
    text = f"🧪 بررسی کامل شد.\nسالم: <b>{healthy}</b>\nخراب/غیرقابل‌خواندن: <b>{len(failed)}</b>"
    if failed:
        text += "\n\n" + "\n".join(f"• <code>{esc(name)}</code>" for name in failed[:15])
    await edit(query, text, back("a_backups"))


async def backup_prune_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_BACKUPS):
        return
    query = update.callback_query
    state = _backup_control_state()
    keep = max(1, int(state.get("keep_daily", 14) or 14) + int(state.get("keep_weekly", 8) or 0) + int(state.get("keep_monthly", 12) or 0))
    removed = prune_operational_backups(SETTINGS.backup_dir, keep=keep)
    with_db(lambda db: audit(db, query.from_user.id, "backup_prune", f"removed={removed};keep={keep}"))
    await query.answer(f"{removed} نسخه قدیمی حذف شد", show_alert=True)
    await a_backups(update, context)


async def _notify_pending_approval(context: ContextTypes.DEFAULT_TYPE, row: dict[str, Any]) -> None:
    keyboard = InlineKeyboardMarkup(
        [[
            InlineKeyboardButton("✅ تأیید دوم", callback_data=f"approval_accept:{row['token']}"),
            InlineKeyboardButton("❌ رد", callback_data=f"approval_reject:{row['token']}"),
        ]]
    )
    for admin_id in _admin_ids_for_permission(PERMISSION_TWO_STEP_APPROVALS):
        if str(admin_id) == str(row.get("requested_by")):
            continue
        try:
            await _telegram_request_with_button_fallback(context.bot.send_message, 
                admin_id,
                "🔐 <b>درخواست تأیید عملیات حساس</b>\n"
                f"درخواست‌کننده: <code>{row.get('requested_by')}</code>\n"
                f"عملیات: <b>{esc(row.get('operation'))}</b>\n"
                f"شرح: {esc(row.get('description'))}\n"
                f"مهلت: {display_dt(row.get('expires_at'))}",
                parse_mode=ParseMode.HTML,
                reply_markup=keyboard,
            )
        except TelegramError:
            logger.warning("Could not send two-step approval to admin %s", admin_id)


async def backup_restore_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_BACKUPS):
        return
    query = update.callback_query
    state = _backup_control_state()
    if not state.get("enabled", True):
        await query.answer("ماژول بکاپ غیرفعال است", show_alert=True)
        return
    try:
        path = _backup_index_path(int(query.data.split(":", 1)[1]))
        payload = load_payload_backup(
            path,
            SETTINGS.backup_dir,
            encryption_key=SETTINGS.backup_encryption_key,
        )
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await query.answer("در حال بازیابی امن…")
    safety = None
    if state.get("safe_restore", True):
        if state.get("encrypted", True) and not SETTINGS.backup_encryption_key:
            await query.answer("برای بکاپ ایمنی، کلید رمزگذاری سرور لازم است", show_alert=True)
            return
        safety = create_payload_backup(
            load_db(),
            SETTINGS.backup_dir,
            encryption_key=SETTINGS.backup_encryption_key if state.get("encrypted", True) else "",
        )
        verify_payload_backup(safety, SETTINGS.backup_dir, encryption_key=SETTINGS.backup_encryption_key)
    with_db(lambda db: (db.clear(), db.update(payload), ensure_control_center(db)))
    with_db(lambda db: audit(db, query.from_user.id, "backup_restore", path.name))
    message = f"✅ دیتابیس از <code>{esc(path.name)}</code> بازیابی و اعتبارسنجی شد."
    if safety:
        message += f"\nبکاپ ایمنی: <code>{esc(safety.name)}</code>"
    await edit(query, message, back("admin_home"))


APPROVAL_OPERATION_LABELS = {
    "restore_backup": "بازیابی بکاپ",
    "broadcast_all": "ارسال همگانی",
    "bulk_vip_extension": "تمدید گروهی VIP",
    "admin_remove": "حذف ادمین",
    "admin_all_permissions": "همه مجوزهای ادمین",
}


async def a_approvals(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_TWO_STEP_APPROVALS):
        return
    query = update.callback_query
    await query.answer()
    settings = with_db(approval_settings)
    pending = with_db(pending_approvals)
    active_operations = set(settings.get("operations", []))
    rows = [[InlineKeyboardButton("روشن/خاموش سیستم", callback_data="approval_toggle")]]
    operation_buttons = [
        InlineKeyboardButton(
            f"{'✅' if operation in active_operations else '❌'} {label}",
            callback_data=f"approval_op:{operation}",
        )
        for operation, label in APPROVAL_OPERATION_LABELS.items()
    ]
    rows.extend([operation_buttons[index : index + 2] for index in range(0, len(operation_buttons), 2)])
    rows.append(
        [
            InlineKeyboardButton("⏱ ۱۵ دقیقه", callback_data="approval_expiry:15"),
            InlineKeyboardButton("⏱ ۳۰ دقیقه", callback_data="approval_expiry:30"),
            InlineKeyboardButton("⏱ ۶۰ دقیقه", callback_data="approval_expiry:60"),
        ]
    )
    lines = [
        "🔐 <b>کنترل دومرحله‌ای</b>",
        f"وضعیت: <b>{'فعال' if settings.get('enabled') else 'غیرفعال'}</b>",
        f"مهلت تأیید: <b>{int(settings.get('expires_minutes', 30))} دقیقه</b>",
        f"درخواست در انتظار: <b>{len(pending)}</b>",
        "هر عملیات حساس را جداگانه روشن یا خاموش کنید.",
        "",
    ]
    for row in pending[:20]:
        lines.append(
            f"• #{row.get('id')} | {esc(row.get('operation'))} | درخواست‌کننده <code>{row.get('requested_by')}</code>"
        )
        rows.append(
            [
                InlineKeyboardButton("✅ تأیید", callback_data=f"approval_accept:{row['token']}"),
                InlineKeyboardButton("❌ رد", callback_data=f"approval_reject:{row['token']}"),
            ]
        )
    rows += back("admin_home")
    await edit(query, "\n".join(lines), rows)


async def approval_toggle_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_TWO_STEP_APPROVALS):
        return
    query = update.callback_query
    await query.answer()
    def toggle(db: dict[str, Any]) -> bool:
        settings = approval_settings(db)
        settings["enabled"] = not bool(settings.get("enabled"))
        settings["updated_at"] = utc_iso()
        return bool(settings["enabled"])
    enabled = with_db(toggle)
    await query.answer("فعال شد" if enabled else "غیرفعال شد", show_alert=True)
    await a_approvals(update, context)


async def approval_operation_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_TWO_STEP_APPROVALS):
        return
    query = update.callback_query
    await query.answer()
    operation = query.data.split(":", 1)[1]
    if operation not in APPROVAL_OPERATION_LABELS:
        await query.answer("عملیات نامعتبر است", show_alert=True)
        return

    def toggle(db: dict[str, Any]) -> bool:
        settings = approval_settings(db)
        operations = set(settings.get("operations", []))
        if operation in operations:
            operations.remove(operation)
            enabled = False
        else:
            operations.add(operation)
            enabled = True
        settings["operations"] = [name for name in APPROVAL_OPERATION_LABELS if name in operations]
        settings["updated_at"] = utc_iso()
        return enabled

    enabled = with_db(toggle)
    await query.answer("برای این عملیات فعال شد" if enabled else "برای این عملیات غیرفعال شد", show_alert=True)
    await a_approvals(update, context)


async def approval_expiry_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_TWO_STEP_APPROVALS):
        return
    query = update.callback_query
    await query.answer()
    minutes = int(query.data.split(":", 1)[1])
    if minutes not in {15, 30, 60}:
        await query.answer("زمان نامعتبر است", show_alert=True)
        return
    with_db(lambda db: approval_settings(db).update({"expires_minutes": minutes, "updated_at": utc_iso()}))
    await query.answer(f"مهلت روی {minutes} دقیقه تنظیم شد", show_alert=True)
    await a_approvals(update, context)


async def _execute_approved_action(context: ContextTypes.DEFAULT_TYPE, row: dict[str, Any]) -> str:
    operation = row.get("operation")
    payload = row.get("payload", {})
    if operation == "restore_backup":
        path = SETTINGS.backup_dir / str(payload.get("filename"))
        restored = load_backup(path, SETTINGS.backup_dir)
        safety = create_backup(load_db(), SETTINGS.backup_dir, label="before-restore")
        with_db(lambda db: (db.clear(), db.update(restored)))
        return f"دیتابیس از {path.name} بازیابی شد؛ بکاپ ایمنی {safety.name} ساخته شد"
    if operation == "admin_remove":
        uid = str(payload.get("uid"))
        with_db(lambda db: remove_delegated_admin(db, uid))
        return f"ادمین {uid} حذف شد"
    if operation == "admin_all_permissions":
        uid = str(payload.get("uid"))
        mode = str(payload.get("mode"))
        with_db(lambda db: set_permissions(db, uid, ALL_PERMISSIONS if mode == "on" else (), row.get("requested_by")))
        return f"مجوزهای ادمین {uid} بروزرسانی شد"
    if operation == "bulk_vip_extension":
        days = int(payload.get("days", 0) or 0)
        def extend(db: dict[str, Any]) -> int:
            count = 0
            for uid in list(db.get("vip_users", {})):
                if is_vip(db, uid):
                    activate_vip(db, uid, days)
                    count += 1
            return count
        count = with_db(extend)
        return f"{count} کاربر به مدت {days} روز تمدید شدند"
    if operation == "broadcast_all":
        message = str(payload.get("message") or "")
        recipients = user_segments(load_db(), "all")
        job = with_db(
            lambda db: enqueue_broadcast(
                db,
                admin_id=row.get("requested_by"),
                segment="all",
                recipients=recipients,
                message=message,
                two_step=True,
            )
        )
        return f"ارسال همگانی وارد صف شد؛ شناسه {job['id']} برای {len(recipients)} کاربر"
    raise ValueError("عملیات تأییدشده پشتیبانی نمی‌شود")


async def approval_review_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_TWO_STEP_APPROVALS):
        return
    query = update.callback_query
    await query.answer()
    action, token = query.data.split(":", 1)
    approve = action.endswith("accept")
    try:
        row = with_db(lambda db: resolve_pending_approval(db, token, query.from_user.id, approve))
        result = "درخواست رد شد"
        if approve:
            result = await _execute_approved_action(context, row)
            with_db(
                lambda db: next(
                    (
                        item.update({"executed_at": utc_iso(), "execution_result": result})
                        for item in db.get("pending_admin_actions", [])
                        if item.get("token") == token
                    ),
                    None,
                )
            )
        with_db(lambda db: audit(db, query.from_user.id, "two_step_review", f"{token}:{approve}"))
    except (ValueError, TelegramError) as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await mark_callback_message(query, "✅ " + result if approve else "❌ درخواست رد شد")
    try:
        await _telegram_request_with_button_fallback(context.bot.send_message, int(row["requested_by"]), f"🔐 نتیجه عملیات: {result}")
    except TelegramError:
        pass


async def signal_analysts(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SIGNAL_RESULTS):
        return
    query = update.callback_query
    await query.answer()
    rows = analyst_performance(load_db())
    lines = ["🏅 <b>رتبه‌بندی تحلیل‌گران</b>", ""]
    for index, item in enumerate(rows[:20], start=1):
        lines.append(
            f"{index}. ادمین <code>{esc(item['admin_id'])}</code> | سیگنال {item['total']} | "
            f"وین‌ریت <b>{item['win_rate']:.1f}%</b> | میانگین R/R <b>{item['average_rr']:.2f}</b> | "
            f"سود ثبت‌شده <b>{item['profit_sum']:.2f}%</b> | بهترین نماد <b>{esc(item['best_symbol'])}</b>"
        )
    if not rows:
        lines.append("داده‌ای برای رتبه‌بندی وجود ندارد.")
    await edit(query, "\n".join(lines), back("a_signal_results"))


async def signal_tracking_panel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SIGNAL_RESULTS):
        return
    query = update.callback_query
    await query.answer()
    settings = load_db().get("settings", {}).get("signalTracking", {})
    enabled = bool(settings.get("enabled", True))
    auto_publish = bool(settings.get("auto_publish", False))
    supported = "XAUUSD، XAGUSD، EURUSD، GBPUSD، USDJPY، BTC/ETH، US100، GER40، US500"
    rows = [
        [InlineKeyboardButton("روشن/خاموش ردیابی", callback_data="sig_tracking_toggle:enabled")],
        [InlineKeyboardButton("روشن/خاموش انتشار خودکار", callback_data="sig_tracking_toggle:auto_publish")],
        [InlineKeyboardButton("🔍 بررسی همین حالا", callback_data="sig_tracking_run")],
        back("a_signal_results")[0],
    ]
    await edit(
        query,
        "🤖 <b>ردیابی خودکار سیگنال</b>\n\n"
        f"ردیابی: <b>{'فعال' if enabled else 'غیرفعال'}</b>\n"
        f"انتشار خودکار نتیجه: <b>{'فعال' if auto_publish else 'نیازمند تأیید ادمین'}</b>\n"
        f"نمادهای پشتیبانی‌شده: <code>{supported}</code>\n\n"
        "برای جلوگیری از نتیجه اشتباه، حالت پیش‌فرض فقط پیشنهاد نتیجه به ادمین است.",
        rows,
    )


async def signal_tracking_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SIGNAL_RESULTS):
        return
    query = update.callback_query
    await query.answer()
    key = query.data.split(":", 1)[1]
    def toggle(db: dict[str, Any]) -> bool:
        settings = db.setdefault("settings", {}).setdefault("signalTracking", {})
        settings[key] = not bool(settings.get(key, key == "enabled"))
        settings["updated_at"] = utc_iso()
        return bool(settings[key])
    value = with_db(toggle)
    await query.answer("فعال شد" if value else "غیرفعال شد", show_alert=True)
    await signal_tracking_panel(update, context)


async def _run_signal_tracking(context: ContextTypes.DEFAULT_TYPE) -> int:
    db = load_db()
    settings = db.get("settings", {}).get("signalTracking", {})
    if not settings.get("enabled", True):
        return 0
    symbols = {
        str(row.get("symbol") or "").upper().replace("/", "")
        for row in db.get("signals", [])
        if isinstance(row, dict) and str(row.get("status") or "open") not in FINAL_SIGNAL_STATUSES
    }
    normalized_symbols = {normalize_market_symbol(symbol) for symbol in symbols if symbol}
    ranges = await fetch_ranges(normalized_symbols, concurrency=4)
    market_ranges = {symbol: value.as_dict() for symbol, value in ranges.items()}
    proposals = with_db(lambda database: tracking_candidates(database, market_ranges))
    auto_publish = bool(settings.get("auto_publish", False))
    for proposal in proposals:
        if auto_publish and not proposal.get("ambiguous"):
            row = with_db(
                lambda database, item=proposal: set_signal_lifecycle(
                    database,
                    item["signal_id"],
                    item["event"],
                    "auto",
                    price=item["price"],
                    source="price_tracker",
                )
            )
            await _refresh_signal_channel_messages(context.bot, row)
            await _publish_signal_update(context.bot, row, _signal_result_message(row))
        else:
            keyboard = InlineKeyboardMarkup(
                [[
                    InlineKeyboardButton(
                        "✅ ثبت نتیجه",
                        callback_data=f"sig_track_accept:{proposal['signal_id']}:{proposal['event']}",
                    ),
                    InlineKeyboardButton(
                        "❌ رد پیشنهاد",
                        callback_data=f"sig_track_reject:{proposal['signal_id']}:{proposal['event']}",
                    ),
                ]]
            )
            for admin_id in _admin_ids_for_permission(PERMISSION_SIGNAL_RESULTS):
                try:
                    await _telegram_request_with_button_fallback(context.bot.send_message, 
                        admin_id,
                        "🤖 <b>پیشنهاد ردیاب قیمت</b>\n"
                        f"سیگنال: <code>#{proposal.get('display_number', proposal['signal_id'])}</code> | {esc(proposal['symbol'])}\n"
                        f"بازه: <code>{proposal['low']} — {proposal['high']}</code> | بسته‌شدن: <code>{proposal['price']}</code>\n"
                        f"منبع: <code>{esc(proposal.get('source'))}</code>\n"
                        f"رویداد پیشنهادی: <b>{esc(signal_status_label(proposal['event']))}</b>"
                        + ("\n⚠️ در یک کندل چند سطح لمس شده؛ تأیید دستی الزامی است." if proposal.get("ambiguous") else ""),
                        parse_mode=ParseMode.HTML,
                        reply_markup=keyboard,
                    )
                except TelegramError:
                    pass
    return len(proposals)


async def signal_tracking_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        await _run_signal_tracking(context)
    except Exception:
        logger.exception("Signal tracking cycle failed")


async def signal_tracking_run(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SIGNAL_RESULTS):
        return
    query = update.callback_query
    await query.answer("در حال بررسی…")
    count = await _run_signal_tracking(context)
    await query.answer(f"{count} رویداد جدید پیدا شد", show_alert=True)


async def signal_tracking_decision(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, PERMISSION_SIGNAL_RESULTS):
        return
    query = update.callback_query
    await query.answer()
    action, signal_id_text, event = query.data.split(":", 2)
    if action.endswith("reject"):
        await mark_callback_message(query, "❌ پیشنهاد رد شد")
        return
    try:
        row = with_db(
            lambda db: set_signal_lifecycle(
                db, int(signal_id_text), event, query.from_user.id, source="tracker_confirmed"
            )
        )
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await _refresh_signal_channel_messages(context.bot, row)
    await _publish_signal_update(context.bot, row, _signal_result_message(row))
    await mark_callback_message(query, "✅ نتیجه ثبت شد")

# ───────────────────────────── Application setup ──────────────────────────────
async def id_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await reply(update, f"👤 User ID: <code>{update.effective_user.id}</code>\n💬 Chat ID: <code>{update.effective_chat.id}</code>")



async def heartbeat_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    write_heartbeat(
        SETTINGS.heartbeat_file,
        status="running",
        details={"bot_username": effective_bot_username()},
    )


async def operational_backup_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    if SETTINGS.database_url:
        path = create_payload_backup(
            load_db(),
            SETTINGS.backup_dir,
            encryption_key=SETTINGS.backup_encryption_key,
        )
    else:
        path = create_operational_backup(
            SETTINGS.db_file,
            SETTINGS.backup_dir,
            encryption_key=SETTINGS.backup_encryption_key,
        )
    uploaded = False
    if SETTINGS.external_backup_url:
        uploaded = await upload_external_backup(
            path,
            SETTINGS.external_backup_url,
            timeout_seconds=max(30, SETTINGS.request_timeout_seconds),
        )
    prune_operational_backups(SETTINGS.backup_dir, keep=30)
    with_db(
        lambda db: db.setdefault("operations", {}).update(
            {
                "last_operational_backup_at": utc_iso(),
                "last_operational_backup_file": path.name,
                "last_external_backup_uploaded": uploaded,
            }
        )
    )


async def observability_persist_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    persist_observability()


async def post_shutdown(application: Application) -> None:
    stop_health_server()
    try:
        write_heartbeat(
            SETTINGS.heartbeat_file,
            status="stopped",
            details={"bot_username": effective_bot_username()},
        )
    except OSError:
        logger.exception("Could not write shutdown heartbeat")
    try:
        from modules.signal import shutdown_signal_executor
        shutdown_signal_executor()
    except Exception:
        logger.exception("Could not shut down signal image executor")


async def check_order_notifications(context: ContextTypes.DEFAULT_TYPE) -> None:
    # Recover abandoned approval claims. Any one-use invite created before a
    # process crash is revoked best-effort before the order becomes pending.
    stale_rows = with_db(stale_vip_order_claims)
    for order in stale_rows:
        revoke_error = ""
        invite_link = str(order.get("processing_invite_link") or "")
        if invite_link:
            try:
                await context.bot.revoke_chat_invite_link(
                    chat_id=SETTINGS.private_channel_id,
                    invite_link=invite_link,
                )
            except BadRequest:
                # Already revoked/expired/not found is safe for recovery.
                pass
            except TelegramError as exc:
                revoke_error = f"invite revoke failed: {exc.__class__.__name__}"
                logger.warning("Could not revoke stale approval invite for %s", order.get("order_id"))
        stale_order_id = str(order.get("order_id"))
        with_db(
            lambda db, oid=stale_order_id, err=revoke_error: recover_stale_order_claim(db, oid, err)
        )

    def collect(db: dict) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        admin_rows = [
            dict(order)
            for order in db.get("vip_orders", [])
            if isinstance(order, dict)
            and order.get("status") == "pending"
            and not order.get("admin_notified_at")
            and _notification_due(order, "admin")
        ][-20:]
        user_rows = [
            dict(order)
            for order in db.get("vip_orders", [])
            if isinstance(order, dict)
            and order.get("status") in {"approved", "rejected"}
            and not order.get("user_notified_at")
            and _notification_due(order, "user")
        ][-50:]
        return admin_rows, user_rows

    admin_rows, user_rows = with_db(collect)
    for order in admin_rows:
        success = await _notify_admins_about_order(context.bot, order)
        with_db(
            lambda db, oid=order["order_id"], ok=success: _mark_order_admin_notified(db, oid)
            if ok
            else _mark_order_admin_notify_failed(db, oid)
        )
    for order in user_rows:
        success = await _notify_order_user(context.bot, order)
        with_db(lambda db, oid=order["order_id"], ok=success: _mark_order_user_notification(db, oid, ok))


async def check_contest_deadlines(context: ContextTypes.DEFAULT_TYPE) -> None:
    candidates = with_db(refresh_all_contests)
    if not candidates:
        return
    labels = {"price": "قیمت", "chart": "چارت", "candle": "کندل"}
    for item in candidates:
        text = (
            f"⏰ زمان مسابقه {labels.get(item.get('type'), item.get('type'))} پایان یافت.\n"
            f"شناسه: <code>{esc(item.get('id'))}</code>\n"
            "برای ثبت نتیجه وارد پنل مسابقات شوید."
        )
        delivered = False
        errors: list[str] = []
        for admin_id in _admin_ids_for_permission(PERMISSION_CONTESTS):
            try:
                await _telegram_request_with_button_fallback(context.bot.send_message, admin_id, text, parse_mode=ParseMode.HTML)
                delivered = True
            except TelegramError as exc:
                errors.append(exc.__class__.__name__)
                logger.warning("Could not notify admin %s about contest deadline", admin_id)
        error_summary = ",".join(errors)
        with_db(
            lambda db, row=item, ok=delivered, err=error_summary: mark_deadline_notification_result(
                db,
                str(row.get("type")),
                str(row.get("id")),
                success=ok,
                error=err,
            )
        )



async def post_init(application: Application) -> None:
    # Application.initialize() has already called getMe at this point. Use the
    # authenticated username instead of trusting an optional Railway variable.
    _remember_runtime_bot_username(getattr(application.bot, "username", None))
    load_db()  # creates/migrates the database before accepting updates
    configure_observability(SETTINGS.metrics_file, SETTINGS.heartbeat_file, SETTINGS.heartbeat_max_age_seconds)
    start_health_server(SETTINGS.health_host, SETTINGS.health_port)
    if application.job_queue is None:
        raise RuntimeError('JobQueue is unavailable. Install "python-telegram-bot[job-queue]".')
    write_heartbeat(
        SETTINGS.heartbeat_file,
        status="running",
        details={"bot_username": effective_bot_username()},
    )
    application.job_queue.run_repeating(
        observed_job("heartbeat", heartbeat_job),
        interval=SETTINGS.heartbeat_interval_seconds,
        first=SETTINGS.heartbeat_interval_seconds,
        name="application-heartbeat",
    )
    application.job_queue.run_repeating(
        observed_job("vip_expiry", check_expired_vips),
        interval=SETTINGS.vip_check_interval_seconds,
        first=15,
        name="vip-expiry-check",
    )
    application.job_queue.run_repeating(
        observed_job("contest_deadlines", check_contest_deadlines),
        interval=SETTINGS.contest_check_interval_seconds,
        first=30,
        name="contest-deadline-check",
    )
    application.job_queue.run_repeating(
        observed_job("order_notifications", check_order_notifications),
        interval=SETTINGS.order_notification_interval_seconds,
        first=45,
        name="order-notification-retry",
    )
    application.job_queue.run_repeating(
        observed_job("broadcast_queue", broadcast_queue_job),
        interval=SETTINGS.broadcast_job_interval_seconds,
        first=10,
        name="persistent-broadcast-queue",
    )
    alert_interval = max(15, int(control_module_state(load_db(), "alerts").get("check_seconds", 60) or 60))
    application.job_queue.run_repeating(
        observed_job("price_alerts", check_price_alerts_job),
        interval=alert_interval,
        first=min(60, alert_interval),
        name="personal-price-alerts",
    )
    application.job_queue.run_repeating(
        observed_job("automation", automation_job),
        interval=3600,
        first=90,
        name="management-automation",
    )
    application.job_queue.run_repeating(
        observed_job("privacy_cleanup", privacy_cleanup_job),
        interval=86400,
        first=180,
        name="privacy-retention-cleanup",
    )
    application.job_queue.run_repeating(
        observed_job("signal_tracking", signal_tracking_job),
        interval=SETTINGS.signal_tracking_interval_seconds,
        first=120,
        name="signal-price-tracking",
    )
    application.job_queue.run_repeating(
        observed_job("scheduled_signals", scheduled_signal_job),
        interval=60,
        first=20,
        name="scheduled-signal-publisher",
    )
    application.job_queue.run_repeating(
        observed_job("scenario_evaluation", market_scenario_evaluation_job),
        interval=14400,
        first=600,
        name="scenario-evaluation",
    )
    application.job_queue.run_repeating(
        observed_job("market_morning", market_morning_job),
        interval=300,
        first=75,
        name="morning-market-briefing",
    )
    application.job_queue.run_repeating(
        observed_job("operational_backup", operational_backup_job),
        interval=86400,
        first=300,
        name="encrypted-offsite-backup",
    )
    application.job_queue.run_repeating(
        observed_job("metrics_persist", observability_persist_job),
        interval=60,
        first=60,
        name="metrics-persist",
    )
    await application.bot.set_my_commands(
        [
            ("start", "شروع و نمایش مرکز فرمان"),
            ("menu", "بازکردن منوی دسته‌بندی‌شده"),
            ("signals", "مشاهده سیگنال‌های کانال"),
            ("prices", "مشاهده قیمت بازار"),
            ("account", "داشبورد حساب من"),
            ("support", "پشتیبانی و تیکت‌ها"),
            ("privacy", "حریم خصوصی و اطلاعات من"),
            ("export_me", "دریافت نسخه اطلاعات من"),
            ("delete_me", "درخواست حذف حساب"),
            ("id", "نمایش شناسه کاربر و چت"),
            ("cancel", "لغو عملیات جاری"),
        ]
    )
    me = await application.bot.get_me()
    logger.info("VordexFX bot started as @%s", me.username)



async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    metric_increment("unhandled_update_errors_total")
    if context.error:
        record_observability_error("update", context.error)
    logger.exception("Unhandled update error", exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text("❌ خطای پیش‌بینی‌نشده‌ای رخ داد. دوباره تلاش کنید.")
        except TelegramError:
            pass


async def unknown_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Recover stale buttons by opening their nearest live menu instead of leaving them dead."""
    query = update.callback_query
    data = str(query.data or "")
    context.user_data.clear()

    recovery_routes = (
        (("buy_", "vip_pay_method:"), u_vip),
        (("calc:", "risk:"), u_calc),
        (("contest_price", "contest_candle", "chart_answer:"), u_contests),
        (("sig_result", "sig_stats", "a_signal_results"), a_signal_results),
        (("sig_",), a_signal),
        (("vip_field:", "vip_usdt_toggle"), a_vip_settings),
        (("disc_",), a_disc),
        (("price_alert", "pa_", "usdt_convert"), u_price),
        (("admin_user", "admin_private", "bcast_", "a_users", "a_broadcast"), admin_home),
        (("admin_add", "admin_manage:", "admin_perm:", "admin_perm_all:", "admin_remove:", "a_admins"), a_admins),
        (("reward_points:", "a_reward_points"), a_reward_points),
        (("lesson_",), a_edu),
        (("mission_",), a_missions),
        (("vip_extend", "vip_days:"), a_vip_ext),
        (("ticket_u",), u_support),
        (("ticket_a",), a_tickets),
        (("faq_add", "faq_delete:"), a_faq),
        (("faq:",), u_faq),
        (("price_contest", "pc_", "chart_contest", "chart_duration:", "chart_final:", "candle_contest", "candle_duration:", "contest_rewards_set"), a_contest),
        (("approve:", "reject:", "pending_detail:", "a_pending:"), a_pending),
        (("reward_done:",), a_reward_requests),
        (("redeem:",), u_rewards),
        (("edu_cat:", "lesson:"), u_edu),
        (("price:", "price_energy", "iran_prices", "crypto_", "stock_"), u_price),
        (("nav_user:",), home_callback),
        (("admin_cat:",), admin_home),
        (("u_signal_portal", "user_signal_"), user_signal_portal),
        (("user_watchlist", "watchlist_", "user_journal", "journal_"), user_signal_portal),
        (("a_portfolio", "portfolio_"), a_portfolio),
        (("a_signal_cycle",), admin_signal_cycle),
        (("mi_admin", "mi_news", "mi_scenario", "a_market_intel"), a_market_intel),
        (("mi_", "u_market_intel"), u_market_intel),
    )
    for prefixes, callback in recovery_routes:
        if any(data == prefix or data.startswith(prefix) for prefix in prefixes):
            await callback(update, context)
            return

    await query.answer("منوی دکمه قدیمی تازه‌سازی شد.", show_alert=False)
    await edit(query, user_home_text(query.from_user.id), main_menu(query.from_user.id))


async def portfolio_conversation_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.pop("portfolio_note_uid", None)
    context.user_data.pop("portfolio_result", None)
    context.user_data.pop("journal_result_id", None)
    data = str(update.callback_query.data or "") if update.callback_query else ""
    if data == "a_portfolio":
        await a_portfolio(update, context)
    else:
        await user_journal(update, context)
    return ConversationHandler.END


async def internal_search_conversation_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    data = str(update.callback_query.data or "") if update.callback_query else ""
    if data == "nav_user:growth":
        await user_navigation(update, context)
    else:
        await home_callback(update, context)
    return ConversationHandler.END


async def sales_growth_conversation_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.pop("vip_plan_draft", None)
    context.user_data.pop("vip_plan_edit", None)
    context.user_data.pop("public_discount_draft", None)
    data = str(update.callback_query.data or "") if update.callback_query else ""
    if data == "a_vip_plans":
        await a_vip_plans(update, context)
    elif data == "a_public_discounts":
        await a_public_discounts(update, context)
    else:
        await admin_navigation(update, context)
    return ConversationHandler.END


def build_application() -> Application:
    SETTINGS.persistence_file.parent.mkdir(parents=True, exist_ok=True)
    persistence = PicklePersistence(
        filepath=SETTINGS.persistence_file,
        single_file=True,
        on_flush=False,
        update_interval=15,
    )
    app = (
        Application.builder()
        .token(SETTINGS.bot_token)
        .persistence(persistence)
        .concurrent_updates(False)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    buy_conversation = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(vip_payment_method_select, pattern=r"^vip_pay_method:(?:card|usdt)$"),
            CallbackQueryHandler(buy_has_coupon, pattern=r"^buy_has_coupon$"),
            CallbackQueryHandler(buy_no_coupon, pattern=r"^buy_no_coupon$"),
        ],
        states={
            BUY_COUPON: [MessageHandler(filters.TEXT & ~filters.COMMAND, buy_coupon_text)],
            BUY_RECEIPT: [
                MessageHandler(filters.PHOTO, buy_receipt),
                MessageHandler(~filters.PHOTO & ~filters.COMMAND, buy_receipt_invalid),
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_command),
            CallbackQueryHandler(u_vip, pattern=r"^u_vip$"),
            CallbackQueryHandler(vip_plan_select, pattern=r"^vip_plan:\d+$"),
            CallbackQueryHandler(vip_payment_method_select, pattern=r"^vip_pay_method:(?:card|usdt)$"),
            CallbackQueryHandler(home_callback, pattern=r"^home$"),
        ],
        allow_reentry=True,
        per_message=False,
        name="buy_conversation",
        persistent=True,
    )

    calc_conversation = ConversationHandler(
        entry_points=[CallbackQueryHandler(u_calc, pattern=r"^u_calc$")],
        states={
            CALC_SYMBOL: [CallbackQueryHandler(calc_symbol, pattern=r"^calc:")],
            CALC_BALANCE: [MessageHandler(filters.TEXT & ~filters.COMMAND, calc_balance)],
            CALC_RISK: [
                CallbackQueryHandler(calc_risk_button, pattern=r"^risk:"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, calc_risk_text),
            ],
            CALC_ENTRY: [MessageHandler(filters.TEXT & ~filters.COMMAND, calc_entry)],
            CALC_SL: [MessageHandler(filters.TEXT & ~filters.COMMAND, calc_stop)],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_command),
            CallbackQueryHandler(u_calc, pattern=r"^u_calc$"),
            CallbackQueryHandler(home_callback, pattern=r"^home$"),
        ],
        allow_reentry=True,
        per_message=False,
        name="calc_conversation",
        persistent=True,
    )

    user_contest_conversation = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(contest_price_join, pattern=r"^contest_price$"),
            CallbackQueryHandler(contest_candle_join, pattern=r"^contest_candle$"),
        ],
        states={
            PRICE_GUESS: [MessageHandler(filters.TEXT & ~filters.COMMAND, contest_price_guess)],
            CANDLE_GUESS: [MessageHandler(filters.TEXT & ~filters.COMMAND, candle_guess)],
        },
        fallbacks=[CommandHandler("cancel", cancel_command), CallbackQueryHandler(u_contests, pattern=r"^u_contests$")],
        allow_reentry=True,
        per_message=False,
        name="user_contest_conversation",
        persistent=True,
    )

    signal_conversation = ConversationHandler(
        entry_points=[CallbackQueryHandler(a_signal, pattern=r"^a_signal$")],
        states={
            SIG_SYMBOL: [
                CallbackQueryHandler(signal_symbol, pattern=r"^sig_symbol:"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, signal_symbol_text),
            ],
            SIG_TYPE: [CallbackQueryHandler(signal_side, pattern=r"^sig_side:")],
            SIG_ENTRY: [MessageHandler(filters.TEXT & ~filters.COMMAND, signal_entry)],
            SIG_TP: [MessageHandler(filters.TEXT & ~filters.COMMAND, signal_targets)],
            SIG_SL: [MessageHandler(filters.TEXT & ~filters.COMMAND, signal_stop)],
            SIG_RISK: [
                CallbackQueryHandler(signal_risk_button, pattern=r"^sig_risk:"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, signal_risk_text),
            ],
            SIG_TIMEFRAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, signal_timeframe)],
            SIG_ANALYSIS: [MessageHandler(filters.TEXT & ~filters.COMMAND, signal_analysis)],
            SIG_VOLATILITY: [MessageHandler(filters.TEXT & ~filters.COMMAND, signal_volatility)],
            SIG_STRATEGY: [MessageHandler(filters.TEXT & ~filters.COMMAND, signal_strategy)],
            SIG_CONFIDENCE: [MessageHandler(filters.TEXT & ~filters.COMMAND, signal_confidence)],
            SIG_NOTES: [MessageHandler(filters.TEXT & ~filters.COMMAND, signal_notes)],
            SIG_TARGET: [
                CallbackQueryHandler(signal_target, pattern=r"^sig_target:(?:public|private|both)$"),
                CallbackQueryHandler(signal_preview_target, pattern=r"^sig_preview_target$"),
                CallbackQueryHandler(signal_publish_now, pattern=r"^sig_publish_now$"),
                CallbackQueryHandler(signal_schedule_start, pattern=r"^sig_schedule_start$"),
            ],
            SIG_SCHEDULE_TIME: [MessageHandler(filters.TEXT & ~filters.COMMAND, signal_schedule_input)],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_command),
            CallbackQueryHandler(a_signal, pattern=r"^a_signal$"),
            CallbackQueryHandler(admin_home, pattern=r"^admin_home$"),
        ],
        allow_reentry=True,
        per_message=False,
        name="signal_conversation",
        persistent=True,
    )

    vip_settings_conversation = ConversationHandler(
        entry_points=[CallbackQueryHandler(a_vip_settings, pattern=r"^a_vip_settings$")],
        states={
            VIP_FIELD_VALUE: [
                CallbackQueryHandler(vip_usdt_toggle_handler, pattern=r"^vip_usdt_toggle$"),
                CallbackQueryHandler(vip_field_select, pattern=r"^vip_field:"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, vip_field_value),
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_command),
            CallbackQueryHandler(a_vip_settings, pattern=r"^a_vip_settings$"),
            CallbackQueryHandler(admin_home, pattern=r"^admin_home$"),
        ],
        allow_reentry=True,
        per_message=False,
        name="vip_settings_conversation",
        persistent=True,
    )

    discount_conversation = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(disc_create_start, pattern=r"^disc_create$"),
            CallbackQueryHandler(disc_send_start, pattern=r"^disc_send$"),
            CallbackQueryHandler(disc_random_start, pattern=r"^disc_random$"),
        ],
        states={
            DISC_PERCENT: [
                CallbackQueryHandler(disc_percent_select, pattern=r"^disc_percent:"),
                CallbackQueryHandler(disc_refill_do, pattern=r"^disc_refill_do:"),
            ],
            DISC_SEND_UID: [MessageHandler(filters.TEXT & ~filters.COMMAND, disc_send_uid)],
            DISC_SEND_PERCENT: [CallbackQueryHandler(disc_send_percent, pattern=r"^disc_send_percent:")],
            DISC_RANDOM_PERCENT: [CallbackQueryHandler(disc_random_percent, pattern=r"^disc_random_percent:")],
            DISC_RANDOM_COUNT: [MessageHandler(filters.TEXT & ~filters.COMMAND, disc_random_count)],
        },
        fallbacks=[CommandHandler("cancel", cancel_command), CallbackQueryHandler(a_disc, pattern=r"^a_disc$")],
        allow_reentry=True,
        per_message=False,
        name="discount_conversation",
        persistent=True,
    )

    price_alert_conversation = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(price_alert_new, pattern=r"^price_alert_new$"),
            CallbackQueryHandler(usdt_convert_start, pattern=r"^usdt_convert$"),
        ],
        states={
            PRICE_ALERT_ASSET: [CallbackQueryHandler(price_alert_asset, pattern=r"^pa_asset:")],
            PRICE_ALERT_CONDITION: [CallbackQueryHandler(price_alert_condition, pattern=r"^pa_cond:")],
            PRICE_ALERT_VALUE: [MessageHandler(filters.TEXT & ~filters.COMMAND, price_alert_value)],
            USDT_CONVERT_AMOUNT: [MessageHandler(filters.TEXT & ~filters.COMMAND, usdt_convert_amount)],
        },
        fallbacks=[CommandHandler("cancel", cancel_command), CallbackQueryHandler(u_price, pattern=r"^u_price$")],
        allow_reentry=True,
        per_message=False,
        name="price_alert_conversation",
        persistent=True,
    )

    crypto_search_conversation = ConversationHandler(
        entry_points=[CallbackQueryHandler(crypto_search_start, pattern=r"^crypto_search$")],
        states={
            CRYPTO_SEARCH_INPUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, crypto_search_input),
                CallbackQueryHandler(crypto_search_pick, pattern=r"^crypto_pick:[a-z0-9-]+$"),
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_command),
            CallbackQueryHandler(crypto_search_start, pattern=r"^crypto_search$"),
            CallbackQueryHandler(crypto_menu, pattern=r"^crypto_menu$"),
            CallbackQueryHandler(u_price, pattern=r"^u_price$"),
        ],
        allow_reentry=True,
        per_message=False,
        name="crypto_search_conversation",
        persistent=True,
    )

    stock_search_conversation = ConversationHandler(
        entry_points=[CallbackQueryHandler(stock_search_start, pattern=r"^stock_search$")],
        states={
            STOCK_SEARCH_INPUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, stock_search_input),
                CallbackQueryHandler(stock_search_pick, pattern=r"^stock_pick:[A-Z0-9.\-]+$"),
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_command),
            CallbackQueryHandler(stock_search_start, pattern=r"^stock_search$"),
            CallbackQueryHandler(stock_menu, pattern=r"^stock_menu$"),
            CallbackQueryHandler(u_price, pattern=r"^u_price$"),
        ],
        allow_reentry=True,
        per_message=False,
        name="stock_search_conversation",
        persistent=True,
    )

    admin_user_conversation = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(a_users, pattern=r"^a_users$"),
            CallbackQueryHandler(a_crm, pattern=r"^a_crm$"),
            CallbackQueryHandler(admin_user_points_start, pattern=r"^admin_user_points:"),
            CallbackQueryHandler(admin_user_ban_start, pattern=r"^admin_user_ban:"),
            CallbackQueryHandler(admin_private_add_start, pattern=r"^admin_private_add$"),
        ],
        states={
            ADMIN_USER_SEARCH: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_user_search)],
            ADMIN_USER_POINTS: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_user_points_input)],
            ADMIN_USER_BAN_REASON: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_user_ban_reason)],
            ADMIN_PRIVATE_CHANNEL_DAYS: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_private_add_days)],
        },
        fallbacks=[CommandHandler("cancel", cancel_command), CallbackQueryHandler(admin_home, pattern=r"^admin_home$")],
        allow_reentry=True,
        per_message=False,
        name="admin_user_conversation",
        persistent=True,
    )

    admin_access_conversation = ConversationHandler(
        entry_points=[CallbackQueryHandler(admin_add_start, pattern=r"^admin_add$")],
        states={ADMIN_ADD_ID: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_add_id_input)]},
        fallbacks=[
            CommandHandler("cancel", cancel_command),
            CallbackQueryHandler(a_admins, pattern=r"^a_admins$"),
            CallbackQueryHandler(admin_home, pattern=r"^admin_home$"),
        ],
        allow_reentry=True,
        per_message=False,
        name="admin_access_conversation",
        persistent=True,
    )

    broadcast_conversation = ConversationHandler(
        entry_points=[CallbackQueryHandler(a_broadcast, pattern=r"^a_broadcast$")],
        states={
            BROADCAST_SEGMENT: [CallbackQueryHandler(broadcast_segment, pattern=r"^bcast_segment:")],
            BROADCAST_MESSAGE: [MessageHandler(filters.ALL & ~filters.COMMAND, broadcast_message)],
        },
        fallbacks=[CommandHandler("cancel", cancel_command), CallbackQueryHandler(admin_home, pattern=r"^admin_home$")],
        allow_reentry=True,
        per_message=False,
        name="broadcast_conversation",
        persistent=True,
    )

    reward_points_conversation = ConversationHandler(
        entry_points=[CallbackQueryHandler(reward_points_select, pattern=r"^reward_points:")],
        states={REWARD_POINTS_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, reward_points_input)]},
        fallbacks=[CommandHandler("cancel", cancel_command), CallbackQueryHandler(a_reward_points, pattern=r"^a_reward_points$")],
        allow_reentry=True,
        per_message=False,
        name="reward_points_conversation",
        persistent=True,
    )

    lesson_conversation = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(lesson_add_start, pattern=r"^lesson_add$"),
            CallbackQueryHandler(lesson_edit_start, pattern=r"^lesson_edit:\d+$"),
        ],
        states={
            LESSON_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, lesson_add_input)],
            LESSON_EDIT_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, lesson_edit_input)],
        },
        fallbacks=[CommandHandler("cancel", cancel_command), CallbackQueryHandler(a_edu, pattern=r"^a_edu$")],
        allow_reentry=True,
        per_message=False,
        name="lesson_conversation",
        persistent=True,
    )

    mission_conversation = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(mission_add_start, pattern=r"^mission_add$"),
            CallbackQueryHandler(mission_manual_start, pattern=r"^mission_manual$"),
            CallbackQueryHandler(mission_edit_start, pattern=r"^mission_edit:\d+$"),
        ],
        states={
            MISSION_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, mission_add_input)],
            MISSION_EDIT_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, mission_edit_input)],
            MISSION_MANUAL_UID: [MessageHandler(filters.TEXT & ~filters.COMMAND, mission_manual_uid)],
            MISSION_MANUAL_ID: [CallbackQueryHandler(mission_manual_complete, pattern=r"^mission_manual_id:")],
        },
        fallbacks=[CommandHandler("cancel", cancel_command), CallbackQueryHandler(a_missions, pattern=r"^a_missions$")],
        allow_reentry=True,
        per_message=False,
        name="mission_conversation",
        persistent=True,
    )

    vip_extension_conversation = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(vip_extend_one_start, pattern=r"^vip_extend_one$"),
            CallbackQueryHandler(vip_extend_all_start, pattern=r"^vip_extend_all$"),
        ],
        states={
            VIP_EXT_UID: [MessageHandler(filters.TEXT & ~filters.COMMAND, vip_extend_uid)],
            VIP_EXT_DAYS: [CallbackQueryHandler(vip_extend_days, pattern=r"^vip_days:")],
        },
        fallbacks=[CommandHandler("cancel", cancel_command), CallbackQueryHandler(a_vip_ext, pattern=r"^a_vip_ext$")],
        allow_reentry=True,
        per_message=False,
        name="vip_extension_conversation",
        persistent=True,
    )

    ticket_media_filter = (
        filters.TEXT
        | filters.PHOTO
        | filters.Document.ALL
        | filters.VIDEO
        | filters.VOICE
        | filters.AUDIO
    ) & ~filters.COMMAND
    ticket_conversation = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(ticket_new_start, pattern=r"^ticket_new$"),
            CallbackQueryHandler(ticket_user_reply_start, pattern=r"^ticket_u_reply:\d+$"),
            CallbackQueryHandler(ticket_admin_reply_start, pattern=r"^ticket_a_reply:\d+$"),
            CallbackQueryHandler(ticket_note_start, pattern=r"^ticket_note:\d+$"),
            CallbackQueryHandler(ticket_canned_add_start, pattern=r"^ticket_canned_add$"),
        ],
        states={
            TICKET_NEW_MESSAGE: [
                CallbackQueryHandler(ticket_new_category, pattern=r"^ticket_cat:(?:general|account|payment|signal|education|technical)$"),
                MessageHandler(ticket_media_filter, ticket_new_message),
            ],
            TICKET_USER_REPLY: [MessageHandler(ticket_media_filter, ticket_user_reply_message)],
            TICKET_ADMIN_REPLY: [MessageHandler(ticket_media_filter, ticket_admin_reply_message)],
            TICKET_INTERNAL_NOTE_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, ticket_note_input)],
            TICKET_CANNED_REPLY_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, ticket_canned_add_input)],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_command),
            CallbackQueryHandler(u_support, pattern=r"^u_support$"),
            CallbackQueryHandler(a_tickets, pattern=r"^a_tickets$"),
        ],
        allow_reentry=True,
        per_message=False,
        name="ticket_conversation",
        persistent=True,
    )

    faq_conversation = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(faq_add_start, pattern=r"^faq_add$"),
            CallbackQueryHandler(faq_edit_start, pattern=r"^faq_edit:\d+$"),
            CallbackQueryHandler(faq_search_start, pattern=r"^faq_search$"),
        ],
        states={
            FAQ_ADD_QUESTION: [MessageHandler(filters.TEXT & ~filters.COMMAND, faq_add_question)],
            FAQ_ADD_ANSWER: [MessageHandler(filters.TEXT & ~filters.COMMAND, faq_add_answer)],
            FAQ_EDIT_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, faq_edit_input)],
            FAQ_SEARCH_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, faq_search_input)],
        },
        fallbacks=[CommandHandler("cancel", cancel_command), CallbackQueryHandler(a_faq, pattern=r"^a_faq$")],
        allow_reentry=True,
        per_message=False,
        name="faq_conversation",
        persistent=True,
    )

    contest_reward_conversation = ConversationHandler(
        entry_points=[CallbackQueryHandler(contest_rewards_start, pattern=r"^contest_rewards_set$")],
        states={CONTEST_REWARD_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, contest_rewards_input)]},
        fallbacks=[CommandHandler("cancel", cancel_command), CallbackQueryHandler(a_contest, pattern=r"^a_contest$")],
        allow_reentry=True,
        per_message=False,
        name="contest_reward_conversation",
        persistent=True,
    )

    admin_contest_conversation = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(price_contest_start, pattern=r"^price_contest_start$"),
            CallbackQueryHandler(price_contest_end, pattern=r"^price_contest_end$"),
            CallbackQueryHandler(chart_contest_start, pattern=r"^chart_contest_start$"),
            CallbackQueryHandler(chart_contest_end, pattern=r"^chart_contest_end$"),
            CallbackQueryHandler(candle_contest_start, pattern=r"^candle_contest_start$"),
            CallbackQueryHandler(candle_contest_end, pattern=r"^candle_contest_end$"),
        ],
        states={
            PRICE_CONTEST_SYMBOL: [CallbackQueryHandler(price_contest_symbol, pattern=r"^pc_symbol:")],
            PRICE_CONTEST_MEDIA: [
                CallbackQueryHandler(price_contest_media_skip, pattern=r"^pc_media_skip$"),
                MessageHandler((filters.PHOTO | filters.TEXT) & ~filters.COMMAND, price_contest_media),
            ],
            PRICE_CONTEST_DURATION: [CallbackQueryHandler(price_contest_duration, pattern=r"^pc_duration:")],
            PRICE_CONTEST_FINAL: [MessageHandler(filters.TEXT & ~filters.COMMAND, price_contest_final)],
            CHART_CONTEST_INPUT: [MessageHandler((filters.PHOTO | filters.TEXT) & ~filters.COMMAND, chart_contest_input)],
            CHART_CONTEST_DURATION: [CallbackQueryHandler(chart_contest_duration, pattern=r"^chart_duration:")],
            CHART_CONTEST_FINAL: [CallbackQueryHandler(chart_contest_final, pattern=r"^chart_final:")],
            CANDLE_CONTEST_DURATION: [CallbackQueryHandler(candle_contest_duration, pattern=r"^candle_duration:")],
            CANDLE_CONTEST_FINAL: [MessageHandler(filters.TEXT & ~filters.COMMAND, candle_contest_final)],
        },
        fallbacks=[CommandHandler("cancel", cancel_command), CallbackQueryHandler(a_contest, pattern=r"^a_contest$")],
        allow_reentry=True,
        per_message=False,
        name="admin_contest_conversation",
        persistent=True,
    )

    management_suite_conversation = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(crm_note_start, pattern=r"^crm_note$"),
            CallbackQueryHandler(crm_tag_start, pattern=r"^crm_tag$"),
            CallbackQueryHandler(crm_followup_start, pattern=r"^crm_followup$"),
            CallbackQueryHandler(automation_setting_start, pattern=r"^auto_set:[a-z_]+$"),
            CallbackQueryHandler(shift_set_start, pattern=r"^shift_set:\d+$"),
            CallbackQueryHandler(signal_edit_start, pattern=r"^sig_edit:\d+:(?:stop|entry|add_target|note|target_\d+)$"),
            CallbackQueryHandler(signal_metrics_start, pattern=r"^sig_metrics:\d+$"),
            CallbackQueryHandler(force_join_link_start, pattern=r"^force_join_link_start$"),
            CallbackQueryHandler(control_edit_start, pattern=r"^ecc_edit:[a-z_]+:[a-z_]+$"),
            CallbackQueryHandler(education_buy_start, pattern=r"^edu_buy:\d+$"),
        ],
        states={
            CRM_NOTE_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, crm_note_input)],
            CRM_TAG_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, crm_tag_input)],
            CRM_FOLLOWUP_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, crm_followup_input)],
            AUTOMATION_SETTING_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, automation_setting_input)],
            ADMIN_SHIFT_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, shift_set_input)],
            SIGNAL_EDIT_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, signal_edit_input)],
            SIGNAL_METRICS_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, signal_metrics_input)],
            FORCE_JOIN_LINK_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, force_join_link_input)],
            ENTERPRISE_CONTROL_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, control_edit_input)],
            EDUCATION_RECEIPT: [
                MessageHandler(filters.PHOTO, education_receipt),
                MessageHandler(~filters.PHOTO & ~filters.COMMAND, education_receipt_invalid),
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel_command), CallbackQueryHandler(admin_home, pattern=r"^admin_home$")],
        allow_reentry=True,
        per_message=False,
        name="management_suite_conversation",
        persistent=True,
    )

    internal_search_conversation = ConversationHandler(
        entry_points=[CallbackQueryHandler(internal_search_start, pattern=r"^u_search$")],
        states={
            INTERNAL_SEARCH_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, internal_search_input)],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_command),
            CallbackQueryHandler(internal_search_conversation_cancel, pattern=r"^(?:nav_user:growth|home)$"),
        ],
        allow_reentry=True,
        per_message=False,
        name="internal_search_conversation",
        persistent=True,
    )

    sales_growth_conversation = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(vip_plan_add_start, pattern=r"^vip_plan_add$"),
            CallbackQueryHandler(vip_plan_quick_start, pattern=r"^vip_plan_quick$"),
            CallbackQueryHandler(vip_plan_wizard_start, pattern=r"^vip_plan_wizard$"),
            CallbackQueryHandler(vip_plan_edit_start, pattern=r"^vip_plan_edit:\d+:(?:name|description|price|original_price|duration_days|sales_limit|features|window)$"),
            CallbackQueryHandler(public_discount_add_start, pattern=r"^public_discount_add$"),
            CallbackQueryHandler(public_discount_quick_start, pattern=r"^public_discount_quick$"),
            CallbackQueryHandler(public_discount_wizard_start, pattern=r"^public_discount_wizard$"),
        ],
        states={
            VIP_PLAN_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, vip_plan_add_input)],
            VIP_PLAN_NAME_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, vip_plan_wizard_name)],
            VIP_PLAN_PRICE_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, vip_plan_wizard_price)],
            VIP_PLAN_DAYS_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, vip_plan_wizard_days)],
            VIP_PLAN_AUDIENCE_INPUT: [CallbackQueryHandler(vip_plan_wizard_audience, pattern=r"^vip_plan_audience:(?:all|new|renewal)$")],
            VIP_PLAN_ORIGINAL_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, vip_plan_wizard_original)],
            VIP_PLAN_LIMIT_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, vip_plan_wizard_limit)],
            VIP_PLAN_HIGHLIGHT_INPUT: [CallbackQueryHandler(vip_plan_wizard_highlight, pattern=r"^vip_plan_featured:(?:yes|no)$")],
            VIP_PLAN_FEATURES_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, vip_plan_wizard_features)],
            VIP_PLAN_DESCRIPTION_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, vip_plan_wizard_description)],
            VIP_PLAN_WINDOW_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, vip_plan_wizard_window)],
            VIP_PLAN_EDIT_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, vip_plan_edit_input)],
            PUBLIC_DISCOUNT_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, public_discount_add_input)],
            PUBLIC_CODE_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, public_discount_wizard_code)],
            PUBLIC_PERCENT_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, public_discount_wizard_percent)],
            PUBLIC_WINDOW_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, public_discount_wizard_window)],
            PUBLIC_MAX_USES_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, public_discount_wizard_max_uses)],
            PUBLIC_USER_LIMIT_INPUT: [CallbackQueryHandler(public_discount_wizard_user_limit, pattern=r"^public_user_limit:(?:yes|no)$")],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_command),
            CallbackQueryHandler(vip_plan_edit_cancel, pattern=r"^vip_plan_edit_menu:\d+$"),
            CallbackQueryHandler(sales_growth_conversation_cancel, pattern=r"^(?:a_vip_plans|a_public_discounts|admin_cat:sales)$"),
        ],
        allow_reentry=True,
        per_message=False,
        name="sales_growth_conversation",
        persistent=True,
    )

    portfolio_conversation = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(portfolio_user_search_start, pattern=r"^portfolio_user_search$"),
            CallbackQueryHandler(portfolio_note_start, pattern=r"^portfolio_note:\d+$"),
            CallbackQueryHandler(portfolio_result_start, pattern=r"^portfolio_result:\d+:\d+$"),
            CallbackQueryHandler(journal_result_start, pattern=r"^journal_result:\d+$"),
        ],
        states={
            PORTFOLIO_USER_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, portfolio_user_search_input)],
            JOURNAL_ADMIN_NOTE_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, portfolio_note_input)],
            PORTFOLIO_RESULT_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, portfolio_result_input)],
            JOURNAL_RESULT_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, journal_result_input)],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_command),
            CallbackQueryHandler(portfolio_conversation_cancel, pattern=r"^(?:a_portfolio|user_journal)$"),
        ],
        allow_reentry=True,
        per_message=False,
        name="portfolio_conversation",
        persistent=True,
    )

    app.add_handler(CallbackQueryHandler(feature_gate_guard), group=-4)
    app.add_handler(CallbackQueryHandler(force_join_guard), group=-3)
    app.add_handler(MessageHandler(filters.ALL, force_join_guard), group=-3)
    app.add_handler(CallbackQueryHandler(user_activity_guard), group=-2)
    app.add_handler(MessageHandler(filters.ALL, user_activity_guard), group=-2)
    app.add_handler(CallbackQueryHandler(banned_guard), group=-1)
    app.add_handler(MessageHandler(filters.ALL, banned_guard), group=-1)
    app.add_handler(
        MessageHandler(
            filters.ChatType.CHANNEL & filters.REPLY & (filters.TEXT | filters.CAPTION),
            signal_reply_status_handler,
        ),
        group=1,
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("menu", menu_command))
    app.add_handler(CommandHandler("signals", signals_command))
    app.add_handler(CommandHandler("prices", prices_command))
    app.add_handler(CommandHandler("account", account_command))
    app.add_handler(CommandHandler("support", support_command))
    app.add_handler(CommandHandler("privacy", privacy_command))
    app.add_handler(CommandHandler("export_me", export_me_command))
    app.add_handler(CommandHandler("delete_me", delete_me_command))
    app.add_handler(CommandHandler("id", id_command))
    app.add_handler(CommandHandler("cancel", cancel_command))

    for conversation in (
        buy_conversation,
        calc_conversation,
        user_contest_conversation,
        signal_conversation,
        vip_settings_conversation,
        discount_conversation,
        price_alert_conversation,
        crypto_search_conversation,
        stock_search_conversation,
        admin_user_conversation,
        admin_access_conversation,
        broadcast_conversation,
        reward_points_conversation,
        lesson_conversation,
        mission_conversation,
        vip_extension_conversation,
        ticket_conversation,
        faq_conversation,
        contest_reward_conversation,
        admin_contest_conversation,
        management_suite_conversation,
        internal_search_conversation,
        sales_growth_conversation,
        portfolio_conversation,
    ):
        app.add_handler(conversation)

    simple_handlers = [
        (r"^home$", home_callback),
        (r"^nav_user:(?:more|trade|growth|club|account)$", user_navigation),
        (r"^u_bot_guide$", u_bot_guide),
        (r"^bot_guide:[a-z_]+$", bot_guide_topic),
        (r"^admin_cat:(?:trading|content|sales|users|analytics|system)$", admin_navigation),
        (r"^force_join_check$", force_join_check),
        (r"^admin_home$", admin_home),
        (r"^a_sales_funnel(?::(?:7|30|90))?$", a_sales_funnel),
        (r"^funnel_users:(?:abandoned|viewers):(?:7|30|90):\d+$", sales_funnel_users),
        (r"^a_vip_plans$", a_vip_plans),
        (r"^vip_plan_admin:\d+$", vip_plan_admin_view),
        (r"^vip_plan_edit_menu:\d+$", vip_plan_edit_menu),
        (r"^vip_plan_audience_cycle:\d+$", vip_plan_audience_cycle_handler),
        (r"^vip_plan_toggle:\d+$", vip_plan_toggle_handler),
        (r"^vip_plan_highlight:\d+$", vip_plan_highlight_handler),
        (r"^vip_plan_delete:\d+$", vip_plan_delete_handler),
        (r"^a_public_discounts$", a_public_discounts),
        (r"^public_discount_view:[A-Z0-9_-]+$", public_discount_view),
        (r"^public_discount_toggle:[A-Z0-9_-]+$", public_discount_toggle_handler),
        (r"^public_discount_expire:[A-Z0-9_-]+$", public_discount_expire_handler),
        (r"^public_discount_segment:[A-Z0-9_-]+$", public_discount_segment_menu),
        (r"^pdcseg:[A-Z0-9_-]+:[a-z_]+$", public_discount_segment_do),
        (r"^public_discount_broadcast:[A-Z0-9_-]+$", public_discount_broadcast_confirm),
        (r"^public_discount_broadcast_do:[A-Z0-9_-]+$", public_discount_broadcast_do),
        (r"^a_crm_segments$", a_crm_segments),
        (r"^crm_segment:[a-z_]+:\d+$", crm_segment_members),
        (r"^a_portfolio$", a_portfolio),
        (r"^portfolio_user:\d+$", portfolio_user_view),
        (r"^portfolio_wremove:\d+:[A-Z0-9.]+$", portfolio_watchlist_remove),
        (r"^portfolio_wclear:\d+$", portfolio_watchlist_clear),
        (r"^portfolio_jdelete:\d+:\d+$", portfolio_journal_delete),
        (r"^portfolio_export:\d+$", portfolio_journal_export),
        (r"^a_control_center$", a_control_center),
        (r"^ecc_cat:(?:content|trading|market|growth|management|system)$", control_category_handler),
        (r"^ecc_mod:[a-z_]+$", control_module_handler),
        (r"^ecc_bool:[a-z_]+:[a-z_]+$", control_boolean_handler),
        (r"^ecc_reset:[a-z_]+$", control_reset_handler),
        (r"^ecc_preset:(?:full|safe|default)$", control_preset_handler),
        (r"^ecc_diag$", control_diagnostics_handler),
        (r"^ecc_maintenance$", control_maintenance_panel),
        (r"^ecc_maint:(?:trim|profiles|backups)$", control_maintenance_action),
        (r"^ecc_export$", control_export_handler),
        (r"^ecc_league:(?:start|close)$", control_league_action),
        (r"^a_channel_center$", a_channel_center),
        (r"^a_market_intel$", a_market_intel),
        (r"^mi_admin_calendar$", market_admin_calendar),
        (r"^mi_admin_calendar_refresh:(?:today|tomorrow|week)$", market_admin_calendar),
        (r"^mi_calendar_period:(?:today|tomorrow|week)$", market_admin_calendar_period),
        (r"^mi_calendar_back:(?:today|tomorrow|week)$", market_admin_calendar_period),
        (r"^mi_calendar_toggle:\d+$", market_admin_calendar_toggle),
        (r"^mi_calendar_detail:\d+$", market_admin_calendar_detail),
        (r"^mi_calendar_analysis_toggle$", market_admin_calendar_analysis_toggle),
        (r"^mi_calendar_send:(?:public|private|both)$", market_admin_calendar_send),
        (r"^mi_admin_news(?:_refresh)?$", market_admin_news),
        (r"^mi_news_toggle:\d+$", market_admin_news_toggle),
        (r"^mi_news_send:(?:public|private|both)$", market_admin_news_send),
        (r"^mi_admin_scenario:(?:gold|eurusd)$", market_admin_scenario),
        (r"^mi_scenario_send:(?:gold|eurusd):(?:public|private|both)$", market_admin_scenario_send),
        (r"^mi_admin_generate$", market_admin_generate),
        (r"^mi_admin_review:\d+$", market_admin_review),
        (r"^mi_admin_approve:\d+$", market_admin_approve),
        (r"^mi_admin_reject:\d+$", market_admin_reject),
        (r"^mi_admin_regenerate:\d+$", market_admin_regenerate),
        (r"^mi_admin_toggle:auto_generate$", market_admin_toggle),
        (r"^mi_admin_destination$", market_admin_destination),
        (r"^mi_admin_time:\d{4}$", market_admin_time),
        (r"^mi_scenario_performance$", market_scenario_performance),
        (r"^mi_admin_apis$", market_admin_apis),
        (r"^sig_board:(?:all|public|private):\d+$", signal_board),
        (r"^channel_schedules$", channel_schedules),
        (r"^channel_schedule_cancel:\d+$", channel_schedule_cancel),
        (r"^channel_pin_toggle$", channel_pin_toggle),
        (r"^channel_pin_refresh$", channel_pin_refresh),
        (r"^channel_live_toggle$", channel_live_toggle),
        (r"^force_join_panel$", force_join_panel),
        (r"^force_join_toggle$", force_join_toggle),
        (r"^force_join_test$", force_join_test),
        (r"^crm_open:\d+$", crm_open),
        (r"^crm_followup_clear$", crm_followup_clear),
        (r"^crm_orders:\d+$", crm_orders),
        (r"^crm_edu:\d+$", crm_education_orders),
        (r"^a_automations$", a_automations),
        (r"^a_renewals$", a_renewals),
        (r"^auto_toggle:[a-z_]+$", automation_toggle),
        (r"^renewal_run_now$", renewal_run_now),
        (r"^a_shifts$", a_shifts),
        (r"^shift_toggle:\d+$", shift_toggle_handler),
        (r"^a_backups$", a_backups),
        (r"^backup_create$", backup_create_handler),
        (r"^backup_get:\d+$", backup_get_handler),
        (r"^backup_verify:\d+$", backup_verify_handler),
        (r"^backup_verify_all$", backup_verify_all_handler),
        (r"^backup_prune$", backup_prune_handler),
        (r"^backup_restore:\d+$", backup_restore_handler),
        (r"^a_edu_orders$", a_edu_orders),
        (r"^edu_order_view:EDU-\d+$", education_order_view),
        (r"^edu_order_(?:approve|reject):EDU-\d+$", education_order_review),
        (r"^a_admins$", a_admins),
        (r"^admin_manage:\d+$", admin_manage),
        (r"^admin_perm:\d+:[a-z_]+$", admin_permission_toggle),
        (r"^admin_perm_all:\d+:(?:on|off)$", admin_permissions_all),
        (r"^admin_remove:\d+$", admin_remove),
        (r"^u_account$", u_account),
        (r"^account_notifications$", account_notifications),
        (r"^notification_toggle:[a-z_]+$", notification_toggle_handler),
        (r"^notification_pause:(?:0|8|24)$", notification_pause_handler),
        (r"^notification_tz:(?:tehran|baku|utc)$", notification_timezone_handler),
        (r"^notification_quiet:(?:23_07|22_08|off)$", notification_quiet_handler),
        (r"^u_signal_portal(?::\d+)?$", user_signal_portal),
        (r"^user_signal_view:\d+$", user_signal_view),
        (r"^user_signal_choice:\d+:(?:taken|skipped)$", user_signal_choice_handler),
        (r"^user_signal_stats$", user_signal_stats),
        (r"^user_watchlist$", user_watchlist),
        (r"^watchlist_toggle:[A-Z0-9.]+$", watchlist_toggle_handler),
        (r"^watchlist_alert:[A-Z0-9.]+$", watchlist_alert_toggle_handler),
        (r"^watchlist_clear$", watchlist_clear_handler),
        (r"^user_journal$", user_journal),
        (r"^journal_signal:\d+$", journal_signal_handler),
        (r"^journal_delete:\d+$", journal_delete_handler),
        (r"^journal_export$", journal_export_handler),
        (r"^account_vip$", account_vip),
        (r"^account_education$", account_education),
        (r"^account_rewards$", account_rewards),
        (r"^account_activity$", account_activity),
        (r"^account_privacy$", account_privacy),
        (r"^privacy_export$", privacy_export),
        (r"^privacy_delete_request$", privacy_delete_request),
        (r"^privacy_delete_confirm$", privacy_delete_confirm),
        (r"^privacy_delete_cancel$", privacy_delete_cancel),
        (r"^u_vip$", u_vip),
        (r"^vip_plan:\d+$", vip_plan_select),
        (r"^vip_pay_method:(?:card|usdt)$", vip_payment_method_select),
        (r"^vip_usdt_toggle$", vip_usdt_toggle_handler),
        (r"^u_price$", u_price),
        (r"^u_calendar(?::(?:today|tomorrow|week))?$", user_economic_calendar),
        (r"^u_calendar_refresh:(?:today|tomorrow|week)$", user_economic_calendar),
        (r"^price_energy$", market_energy_price),
        (r"^(?:u_market_intel|mi_refresh)$", u_market_intel),
        (r"^mi_view:(?:gold|eurusd|news|economy|energy|filings)$", market_intel_view),
        (r"^mi_latest_brief$", market_latest_brief),
        (r"^crypto_menu$", crypto_menu),
        (r"^crypto_(?:coin|refresh):[a-z0-9-]+$", crypto_coin_view),
        (r"^stock_menu$", stock_menu),
        (r"^stock_(?:quote|refresh):[A-Z0-9.\-]+$", stock_quote_view),
        (r"^price:", price_fetch),
        (r"^iran_prices(?:_refresh)?$", iran_prices),
        (r"^price_alerts$", price_alerts_menu),
        (r"^price_alert_list$", price_alert_list),
        (r"^price_alert_history$", price_alert_history_handler),
        (r"^pa_toggle:\d+$", price_alert_toggle_handler),
        (r"^pa_delete:\d+$", price_alert_delete),
        (r"^u_score$", u_score),
        (r"^u_contests$", u_contests),
        (r"^contest_chart$", contest_chart_join),
        (r"^chart_answer:", chart_answer),
        (r"^u_referral$", u_referral),
        (r"^u_rewards$", u_rewards),
        (r"^u_my_rewards$", u_my_rewards),
        (r"^redeem:", redeem_reward),
        (r"^u_missions$", u_missions),
        (r"^u_edu$", u_edu),
        (r"^edu_type:(?:free|paid)$", edu_type),
        (r"^edu_cat:", edu_category),
        (r"^lesson:", edu_lesson),
        (r"^lesson_complete:\d+$", lesson_complete_handler),
        (r"^lesson_rate:\d+:[1-5]$", lesson_rate_handler),
        (r"^u_support$", u_support),
        (r"^ticket_user_list$", ticket_user_list),
        (r"^ticket_u:\d+$", ticket_user_detail),
        (r"^u_faq$", u_faq),
        (r"^faq:\d+$", faq_answer),
        (r"^faq_vote:\d+:(?:yes|no)$", faq_vote_handler),
        (r"^faq_noop$", faq_noop),
        (r"^u_leaderboard$", u_leaderboard),
        (r"^approve:", admin_approve),
        (r"^reject:", admin_reject),
        (r"^a_pending(?::\d+)?$", a_pending),
        (r"^pending_detail:[A-Z0-9]+(?::\d+)?$", pending_detail),
        (r"^a_dashboard$", a_dashboard),
        (r"^a_dash:(?:overview|sales|users|support|signals|system)$", admin_dashboard_page),
        (r"^a_logs$", a_logs),
        (r"^a_tickets$", a_tickets),
        (r"^a_tickets_closed$", ticket_admin_closed_list),
        (r"^ticket_a:\d+$", ticket_admin_detail),
        (r"^ticket_a_(?:close|open):\d+$", ticket_admin_status),
        (r"^ticket_priority:\d+:(?:low|normal|high|urgent)$", ticket_priority_handler),
        (r"^ticket_assign_me:\d+$", ticket_assign_me_handler),
        (r"^ticket_rate:\d+:[1-5]$", ticket_rate_handler),
        (r"^ticket_notes:\d+$", ticket_notes_view),
        (r"^ticket_canned$", ticket_canned_panel),
        (r"^ticket_canned_toggle:\d+$", ticket_canned_toggle_handler),
        (r"^ticket_canned_delete:\d+$", ticket_canned_delete_handler),
        (r"^ticket_canned_for:\d+$", ticket_canned_for_ticket),
        (r"^ticket_canned_use:\d+:\d+$", ticket_canned_use_handler),
        (r"^a_faq$", a_faq),
        (r"^faq_manage:\d+$", faq_manage),
        (r"^faq_toggle:\d+$", faq_toggle_admin),
        (r"^faq_delete:\d+$", faq_delete_admin),
        (r"^a_leaderboard$", a_leaderboard),
        (r"^a_contest_stats$", a_contest_stats),
        (r"^a_reward_requests$", a_reward_requests),
        (r"^a_user_rewards(?::\d+)?$", a_user_rewards),
        (r"^a_reward_points$", a_reward_points),
        (r"^admin_user_unban$", admin_user_unban),
        (r"^admin_private_remove$", admin_private_remove),
        (r"^broadcast_queue_panel$", broadcast_queue_panel),
        (r"^broadcast_job_(?:pause|resume|cancel):BC-[A-F0-9]+$", broadcast_job_control),
        (r"^a_export_csv$", a_export_csv),
        (r"^a_export_full$", admin_export_full),
        (r"^a_export_users$", admin_export_users),
        (r"^a_export_activity$", admin_export_activity),
        (r"^a_export_points$", admin_export_points),
        (r"^a_export_transactions$", admin_export_transactions),
        (r"^a_signal_results$", a_signal_results),
        (r"^a_signal_edit$", a_signal_edit),
        (r"^a_signal_delete$", a_signal_delete),
        (r"^a_signal_cycle$", admin_signal_cycle),
        (r"^a_signal_cycle_confirm$", admin_signal_cycle_confirm),
        (r"^a_signal_cycle_reset$", admin_signal_cycle_reset),
        (r"^sig_results_noop$", signal_results_noop),
        (r"^sig_result_view:\d+$", signal_result_view),
        (r"^sig_lifecycle:\d+:[a-z0-9_]+$", signal_lifecycle_handler),
        (r"^sig_edit_menu:\d+$", signal_edit_menu),
        (r"^sig_delete_confirm:\d+$", signal_delete_confirm),
        (r"^sig_delete_execute:\d+$", signal_delete_execute),
        (r"^sig_analysts$", signal_analysts),
        (r"^sig_tracking$", signal_tracking_panel),
        (r"^sig_tracking_toggle:(?:enabled|auto_publish)$", signal_tracking_toggle),
        (r"^sig_tracking_run$", signal_tracking_run),
        (r"^sig_track_(?:accept|reject):\d+:[a-z0-9_]+$", signal_tracking_decision),
        (r"^sig_result_set:\d+:(?:target|stop|cancelled)$", signal_result_set_handler),
        (r"^sig_result_reset:\d+$", signal_result_reset_handler),
        (r"^sig_stats:(?:public|private)$", signal_stats_view),
        (r"^sig_stats_reset:(?:public|private)$", signal_stats_reset),
        (r"^sig_stats_send:(?:public|private):(?:all|7|30)$", signal_stats_send),
        (r"^reward_done:", reward_done),
        (r"^a_disc$", a_disc),
        (r"^disc_list$", disc_list),
        (r"^a_edu$", a_edu),
        (r"^lesson_list$", lesson_list),
        (r"^lesson_manage:\d+$", lesson_manage),
        (r"^lesson_status:\d+:(?:draft|published|archived)$", lesson_status_handler),
        (r"^lesson_duplicate:\d+$", lesson_duplicate_handler),
        (r"^lesson_delete:\d+$", lesson_delete),
        (r"^a_missions$", a_missions),
        (r"^mission_manage:\d+$", mission_manage),
        (r"^mission_toggle:\d+$", mission_toggle_handler),
        (r"^mission_duplicate:\d+$", mission_duplicate_handler),
        (r"^mission_delete:\d+$", mission_delete),
        (r"^a_vip_ext$", a_vip_ext),
        (r"^a_contest$", a_contest),
    ]
    for pattern, callback in simple_handlers:
        app.add_handler(CallbackQueryHandler(callback, pattern=pattern))

    app.add_handler(CallbackQueryHandler(unknown_callback))
    app.add_error_handler(error_handler)
    return app


def main() -> None:
    configure_logging()
    SETTINGS.validate()
    locked = acquire_single_instance(SETTINGS.db_file.parent / ".vordex-bot.lock", wait_seconds=5)
    if not locked:
        logger.info("Process lock disabled for Railway rolling deployment")
    if not SETTINGS.public_channel_id or not SETTINGS.private_channel_id:
        logger.warning("One or more channel IDs are not configured; channel-only features will remain unavailable")
    with_db(ensure_discount_system)
    application = build_application()
    logger.info("Starting polling with resilient Telegram bootstrap retries")
    application.run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=False,
        bootstrap_retries=-1,
    )


if __name__ == "__main__":
    main()
