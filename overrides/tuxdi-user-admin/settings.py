"""Load the deployment settings and enable the Tuxdi admin extension."""
from settings.config import *  # noqa: F401,F403

_extension = "tuxdi_user_admin.apps.UserDeletionConfig"
if _extension not in INSTALLED_APPS:
    INSTALLED_APPS = (*INSTALLED_APPS, _extension)
