from typing import Any

from django.apps import AppConfig
from django.core.checks import Error, Tags, register
from django.core.exceptions import ImproperlyConfigured

from .clients import _options


def check_settings(**kwargs: Any) -> list[Error]:
    """Check configuration shape without credentials, imports or HTTP requests."""
    try:
        _options(require_key=False)
    except ImproperlyConfigured as error:
        return [Error(str(error), id="avatcado_django.E001")]
    return []


class AvatcadoConfig(AppConfig):
    name = "avatcado_django"
    verbose_name = "Avatcado"

    def ready(self) -> None:
        register(Tags.compatibility)(check_settings)
