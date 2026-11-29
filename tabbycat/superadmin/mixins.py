from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import AccessMixin
from django.http import Http404
from django.shortcuts import redirect
from django.utils.translation import gettext_lazy as _


class SuperAdminRequiredMixin(AccessMixin):
    """Verify that the request is on the admin portal and the user is a superuser."""

    def dispatch(self, request, *args, **kwargs):
        if getattr(settings, 'MULTI_TENANT_MODE', False) and not getattr(request, 'is_platform_admin', False):
            raise Http404("SuperAdmin portal is only accessible via the admin domain.")

        if not request.user.is_authenticated:
            return self.handle_no_permission()

        if not request.user.is_superuser:
            messages.error(request, _("Access restricted to platform administrators."))
            return redirect('tabbycat-index')

        return super().dispatch(request, *args, **kwargs)
