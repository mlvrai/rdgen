"""
URL configuration for rdgen project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.urls import path

from rdgenerator import views as views
from rdgenerator import api_views as api_views

# path() and not re_path(): a route must match the whole path and nothing else. The proxy in front
# lets only the runner endpoints through, but it compares the normalized path and may forward the
# raw one, so a prefix match ("/generator/../get_zip") opens the generator to everybody. "$" is not
# enough either, it also matches before a trailing newline (%0A).
urlpatterns = [
    path('', views.generator_view),
    path('generator', views.generator_view),
    path('check_for_file', views.check_for_file),
    path('download', views.download),
    path('updategh', views.update_github_run),
    path('get_png', views.get_png),
    path('save_custom_client', views.save_custom_client),
    path('get_zip', views.get_zip),
    path('cleanzip', views.cleanup_secrets),
    # JSON API endpoints
    path('api/generate', api_views.api_generate),
    path('api/status', api_views.api_status),
]
