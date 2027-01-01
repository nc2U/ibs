import sys

from django.conf import settings
from django.shortcuts import render, redirect
from django.views import generic

from accounts.models import User
from company.models import Company
from ibs.models import ProjectAccountD3
from project.models import Project


_INSTALLATION_COMPLETE = False


def is_installation_complete():
    has_superuser = User.objects.filter(is_superuser=True).exists()
    has_company = Company.objects.exists()
    has_project = Project.objects.exists()
    is_d3 = ProjectAccountD3.objects.exists()
    return has_superuser and has_company and (has_project or is_d3)


def install_check(request):
    global _INSTALLATION_COMPLETE
    is_test = 'test' in sys.argv
    if not is_test and _INSTALLATION_COMPLETE:
        return render(request, 'base-vue.html')

    # Check if basic installation data exists (more comprehensive check)
    installation_complete = is_installation_complete()

    if installation_complete:
        if not is_test:
            _INSTALLATION_COMPLETE = True
        return render(request, 'base-vue.html')
    else:
        return redirect('/install/')


class PrivacyPolicyView(generic.TemplateView):
    """공개 개인정보처리방침 페이지 — DOMAIN_HOST 환경 변수를 동적으로 주입"""
    template_name = 'privacy.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        domain_host = (getattr(settings, 'DOMAIN_HOST', '') or '').strip().rstrip('/')
        if not domain_host:
            domain_host = self.request.build_absolute_uri('/').rstrip('/')
        elif not domain_host.startswith(('http://', 'https://')):
            domain_host = f'https://{domain_host}'
        context['domain_host'] = domain_host
        return context


class CustomHandler404(generic.View):
    def dispatch(self, request, *args, **kwargs):
        context = {}
        return render(request, "errors/404.html", context, status=404)


def handler500(request):
    context = {}
    response = render(request, "errors/500.html", context=context)
    response.status_code = 500
    return response
