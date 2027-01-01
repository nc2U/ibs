import re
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


def _format_company_display_name(raw_name: str) -> str:
    """'주식회사 OOO' / 'OOO 주식회사' 등을 '(주)OOO' / 'OOO(주)' 형태로 정규화"""
    name = (raw_name or '').strip()
    if not name:
        return ''
    name = re.sub(r'^주식회사\s*', '(주)', name)
    name = re.sub(r'\s*주식회사$', '(주)', name)
    return name.replace('주식회사', '(주)')


def _korean_topic_particle(text: str) -> str:
    """앞 단어의 마지막 글자 받침 유무에 따라 조사 '은'/'는'을 반환"""
    cleaned = (text or '').rstrip(')]}.\'" ')
    if not cleaned:
        return '는'
    ch = cleaned[-1]
    code = ord(ch)
    if 0xAC00 <= code <= 0xD7A3:
        return '은' if (code - 0xAC00) % 28 != 0 else '는'
    if ch in '013678' or ch.lower() in 'lmnr':
        return '은'
    return '는'


class PrivacyPolicyView(generic.TemplateView):
    """공개 개인정보처리방침 페이지 — DOMAIN_HOST 및 대표 회사명을 동적으로 주입"""
    template_name = 'privacy.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        domain_host = (getattr(settings, 'DOMAIN_HOST', '') or '').strip().rstrip('/')
        if not domain_host:
            domain_host = self.request.build_absolute_uri('/').rstrip('/')
        elif not domain_host.startswith(('http://', 'https://')):
            domain_host = f'https://{domain_host}'
        context['domain_host'] = domain_host

        company = Company.objects.filter(is_default=True).first() or Company.objects.order_by('id').first()
        company_name = _format_company_display_name(company.name) if company and company.name else '당사'
        context['company_name'] = company_name
        context['company_topic_particle'] = _korean_topic_particle(company_name)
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
