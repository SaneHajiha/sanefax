# آزمایش نصب
فقط ماشین آزمایشی EL8 با Issabel 5 و Asterisk 20. Snapshot الزامی.
نصب از سورس: git clone https://github.com/SaneHajiha/sanefax.git && cd sanefax && bash install.sh
پورت 9443، گواهی self-signed، محدودیت IP در برنامه. فایروال دستکاری نمی‌شود. در صورت نیاز دسترسی فقط از subnet مدیریت را مجاز کنید.
دریافت: Custom Destination برابر sanefax-rx,s,1 و اتصال DID اختصاصی به آن. تغییر Inbound Route خودکار نیست.
ارسال: بعد از تست مسیر و محدودیت مقصد، فایل root-owned /etc/sanefax-destination-regex با regex دقیق شماره آزمایشی ایجاد کنید و سپس touch /etc/sanefax-outbound-enabled. برای توقف حذف فایل فعال‌سازی. هیچ retry خودکاری وجود ندارد.
وضعیت unknown به معنی نیاز به بررسی دستی است و ارسال جدید را متوقف می‌کند. هنوز ابزار رفع وضعیت unknown پیاده نشده است.
پیش از تولید: تست permission های AGI و shared storage با SELinux، جداسازی parser، محدودیت منابع و صفحات، TLS معتبر، rate limit، چند صندوق و DID، گزارش کامل، مدیریت کاربران و حذف، backup/restore، upgrade/rollback، اعلان، تست تماس واقعی و recovery الزامی است.
