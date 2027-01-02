from allauth.account.adapter import DefaultAccountAdapter


class NoSignupAccountAdapter(DefaultAccountAdapter):
    """사내 전용 시스템: django-allauth 직접 회원가입(/accounts/signup/) 원천 차단."""

    def is_open_for_signup(self, request):
        return False
