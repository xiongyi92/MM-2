import os, django
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "openstack_dashboard.settings")
django.setup()
from django.conf import settings
from django.contrib.staticfiles import finders

print("STATIC_ROOT =", settings.STATIC_ROOT)
print("FINDERS =", settings.STATICFILES_FINDERS)
print("PRECOMPILERS =", getattr(settings, "COMPRESS_PRECOMPILERS", None))
print("COMPRESS_ROOT =", getattr(settings, "COMPRESS_ROOT", None))
print("COMPRESS_OFFLINE =", getattr(settings, "COMPRESS_OFFLINE", None))
target = "horizon/lib/font_awesome/scss/font-awesome.scss"
print("finders.find ->", finders.find(target))
print("exists in STATIC_ROOT ->", os.path.exists(os.path.join(settings.STATIC_ROOT, target)))
