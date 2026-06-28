# محتویات بسته VordexFX PRO Bot 4.2.4

این نسخه یک بسته All-in-One است و تمام اجزای لازم را مستقیماً در ZIP اصلی دارد.

```text
main.py, bot.py, config.py
core/                 # DB، Backup، Observability، Domain و زیرساخت
modules/              # ۳۹ ماژول کنترلی و قابلیت‌های عملیاتی
ui/                   # Factory یکپارچه دکمه و Custom Emoji
assets/ui_stickers/   # Emoji 100px، Sticker 512px و Preview
scripts/              # Preflight، Backup، Docker entrypoint و Emoji setup
webapp/               # Mini App قبلی؛ بدون تغییر در نسخه 4
systemd/, nginx/    # استقرار VPS
tests/                # ۲۵۴ تست خودکار
data/                 # Seed پاک؛ SQLite در اولین اجرا ساخته می‌شود
```

## فایل‌های مهم نسخه 4

```text
modules/admin_control_center.py
modules/portfolio.py
modules/education.py
modules/missions.py
modules/support.py
modules/advanced_features.py
modules/broadcast_queue.py
modules/sales_growth.py        # پلن‌ساز، قیف فروش و کد عمومی زمان‌دار
modules/user_experience.py      # آموزش ربات و جست‌وجوی داخلی
core/backup_service.py
V4.0.0_ENTERPRISE_ADMIN_CONTROL_FA.md
IMPLEMENTATION_MATRIX_FA.md
MIGRATION_GUIDE_V4_FA.md
```

`vordex_runtime.zip` در ریشه بسته، Fallback مخصوص Build ناقص GitHub/Railway است. `restore_runtime.py` پس از کنترل SHA-256 و CRC فقط فایل‌های مفقود را استخراج می‌کند و فایل‌های موجود یا دیتابیس را بازنویسی نمی‌کند.


## فایل‌های نسخه 4.2.4

```text
vordex_runtime.zip                 # Runtime بازیابی خودکار Build
V4.0.1_RAILWAY_BUILD_FIX_FA.md     # گزارش اصلاح خطای Railway
V4.1.0_SIGNAL_TEMPLATE_ADMIN_CONTROL_FA.md  # گزارش پایه قالب سیگنال
V4.2.0_UX_SALES_CRM_REPORT_FA.md             # گزارش آموزش، فروش و CRM نسخه 4.2.0
V4.2.1_USDT_PAYMENT_REPORT_FA.md           # گزارش پرداخت تتر و کنترل دسترسی
V4.2.2_MAIN_BUILD_HARDENING_FA.md            # گزارش اصلاح Main و Railway Build
V4.2.3_BOT_USERNAME_RAILWAY_FIX_FA.md         # اصلاح BOT_USERNAME در Railway
V4.2.4_PUBLIC_DISCOUNT_TICKET_MEDIA_FIX_FA.md # کد هفت‌روزه و پیوست تیکت
assets/signal_theme_reference.png  # قالب جدید Storm/Vortex
docs/signal-preview-buy.png        # پیش‌نمایش BUY
docs/signal-preview-sell.png       # پیش‌نمایش SELL
```
