SECRET_KEY = "local-test-settings"
INSTALLED_APPS = ["avatcado_django"]
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
AVATCADO = {"API_KEY": ""}

TEST_RUNNER = "tests.runner.RequiredTests"
