from functools import wraps

from django.http import Http404
from django.http.request import split_domain_port

LOCAL_HOSTS = {'127.0.0.1', 'localhost', '[::1]'}
PROXY_HEADERS = ('HTTP_X_FORWARDED_FOR', 'HTTP_X_REAL_IP', 'HTTP_X_FORWARDED_PROTO', 'HTTP_FORWARDED')


def local_only(view):
    """404 unless the request was made on the server itself (curl or a tunnel over SSH).

    The pages and the API that order builds have no login. The proxy is not supposed to forward
    them; this keeps a mistake in its configuration from opening them. The proxy always adds its
    headers and passes the public host name, and a visitor cannot take either away.
    """
    @wraps(view)
    def guarded(request, *args, **kwargs):
        host, _ = split_domain_port(request.get_host())
        if host not in LOCAL_HOSTS or any(h in request.META for h in PROXY_HEADERS):
            raise Http404
        return view(request, *args, **kwargs)
    return guarded
