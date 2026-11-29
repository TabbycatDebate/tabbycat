from django.conf import settings


def tenant_context(request):
    """
    Adds the current tenant and portal URLs to the context of all templates.
    """
    configured_base = getattr(settings, 'TABBYCAT_BASE_DOMAIN', 'example.com')
    host_header = request.get_host() if hasattr(request, 'get_host') else ''
    hostname = host_header.split(':')[0].lower()
    port_suffix = f":{host_header.split(':')[1]}" if ':' in host_header else ''
    scheme = getattr(request, 'scheme', 'http')

    # Keep *.localhost users on *.localhost so browser DNS works without /etc/hosts
    if hostname == 'localhost' or hostname.endswith('.localhost'):
        portal_base_domain = 'localhost'
    else:
        portal_base_domain = configured_base

    return {
        'tenant': getattr(request, 'tenant', None),
        'is_platform_admin': getattr(request, 'is_platform_admin', False),
        'is_client_portal': getattr(request, 'is_client_portal', False),
        'portal_scheme': scheme,
        'portal_base_domain': portal_base_domain,
        'portal_port_suffix': port_suffix,
        'client_portal_url': f"{scheme}://client.{portal_base_domain}{port_suffix}/accounts/dashboard/",
        'admin_portal_url': f"{scheme}://admin.{portal_base_domain}{port_suffix}/superadmin/",
    }
