from django.conf import settings
from django.db.models import Case, Q, Value, When

from tournaments.models import Tournament


def debate_context(request):
    all_tournaments = Tournament.objects.none()
    if hasattr(request, 'tenant') and request.tenant:
        all_tournaments = Tournament.objects.filter(active=True, tenant=request.tenant)
    elif not getattr(settings, 'MULTI_TENANT_MODE', False):
        all_tournaments = Tournament.objects.filter(active=True)

    context = {
        'tabbycat_version': settings.TABBYCAT_VERSION or "",
        'tabbycat_codename': settings.TABBYCAT_CODENAME or "no codename",
        'all_tournaments': all_tournaments,
        'disable_sentry': getattr(settings, 'DISABLE_SENTRY', False),
        'on_local': getattr(settings, 'ON_LOCAL', False),
        'hmr': getattr(settings, 'USE_WEBPACK_SERVER', False),
    }

    if hasattr(request, 'tournament'):
        current_round = request.tournament.current_round

        # Put the current tournament first, include it even if inactive
        tournaments_qs = Tournament.objects.filter(
            Q(active=True) | Q(pk=request.tournament.pk),
        )
        if hasattr(request, 'tenant') and request.tenant:
            tournaments_qs = tournaments_qs.filter(tenant=request.tenant)
        elif getattr(settings, 'MULTI_TENANT_MODE', False) and not getattr(request, 'is_platform_admin', False):
            tournaments_qs = tournaments_qs.filter(tenant__isnull=True)
        context['all_tournaments'] = tournaments_qs.annotate(
            is_current=Case(
                When(pk=request.tournament.pk, then=Value(0)),
                default=Value(1),
            ),
        ).order_by('is_current', 'seq')

        context.update({
            'tournament': request.tournament,
            'pref': request.tournament.preferences.by_name(),
            'current_round': current_round,
        })
        if hasattr(request, 'round'):
            context['round'] = request.round

    return context
