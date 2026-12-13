<script lang="ts" setup>
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useAccount } from '@/store/pinia/account'
import { usePhilosophy } from '@/store/pinia/philosophy'
import LoginForm from './components/LoginForm.vue'
import FindPassword from '@/views/_Accounts/components/FindPassword.vue'
import ThemeSwitcher from '@/components/ThemeSwitcher/Index.vue'
import CompanyPhilosophyModal from '@/components/Modals/CompanyPhilosophyModal.vue'

const formName = ref('login')
const isSubmitting = ref(false)
const accStore = useAccount()
const router = useRouter()
const philosophyStore = usePhilosophy()

const philosophy = computed(() => philosophyStore.philosophy)
const featuredInfo = computed(() => philosophyStore.featuredInfo)

onMounted(() => {
  philosophyStore.fetchPhilosophy()
})

const resolveSafeRedirect = (redirect: unknown): string => {
  if (typeof redirect !== 'string') return ''
  const trimmed = redirect.trim()
  if (
    !trimmed.startsWith('/') ||
    trimmed.startsWith('//') ||
    trimmed.startsWith('/accounts/login')
  ) {
    return ''
  }
  return trimmed
}

const onSubmit = async (payload: { email: string; password: string; redirect: string }) => {
  if (isSubmitting.value) return
  isSubmitting.value = true
  try {
    const user = await accStore.login(payload)
    if (user && (user.profile || user.is_superuser)) {
      const target = resolveSafeRedirect(payload.redirect)
      if (target) await router.push(target)
      else await router.push({ name: 'Home' })
    }
  } finally {
    isSubmitting.value = false
  }
}

const toLogin = () => (formName.value = 'login')
const findPass = () => (formName.value = 'pass')

const passwordReset = async (payload: { email: string }) => {
  if (isSubmitting.value) return
  isSubmitting.value = true
  try {
    const ok = await accStore.passReset(payload)
    if (ok) formName.value = 'login'
  } finally {
    isSubmitting.value = false
  }
}
</script>

<template>
  <div class="bg-more-light min-vh-100 d-flex flex-row align-items-center py-4">
    <div class="position-fixed top-0 end-0 p-3" style="z-index: 1050">
      <ThemeSwitcher size="lg" tooltip-location="bottom" />
    </div>

    <CContainer>
      <CRow class="justify-content-center">
        <CCol md="10" lg="10" xl="9">
          <CCard class="overflow-hidden border-0 shadow-sm">
            <CRow class="g-0">
              <!-- 좌측: 데스크톱 브랜드 철학 패널 -->
              <CCol
                lg="6"
                class="d-none d-lg-flex flex-column justify-content-between p-5 text-white brand-panel"
              >
                <div>
                  <div class="d-flex align-items-center mb-3">
                    <span class="brand-line me-2" />
                    <span class="brand-eyebrow fw-bold">
                      {{ philosophy.purpose_label }} · {{ philosophy.purpose_title }}
                    </span>
                  </div>
                  <p class="brand-lead mb-2">
                    {{ philosophy.purpose_lead }}
                  </p>
                  <h3 class="fw-bold mb-4 text-white">
                    {{ philosophy.purpose_headline }}
                  </h3>

                  <div class="mission-card p-3 mb-4">
                    <div class="d-flex align-items-center justify-content-between mb-2">
                      <span class="brand-eyebrow fw-bold">
                        {{ philosophy.mission_label }} · {{ philosophy.mission_title }}
                      </span>
                      <span class="badge bg-light text-body">
                        {{ philosophy.mission_badge }}
                      </span>
                    </div>
                    <div class="mission-copy fw-bold">
                      {{ philosophy.mission_headline }}
                    </div>
                  </div>
                </div>

                <div class="featured-card p-3">
                  <div class="d-flex align-items-center justify-content-between mb-1">
                    <span class="badge bg-primary text-white">
                      {{ featuredInfo.badge }}
                    </span>
                    <span class="small opacity-75">
                      {{ featuredInfo.item.no }} · {{ featuredInfo.item.title }}
                    </span>
                  </div>
                  <div class="fw-bold mb-2">
                    {{ featuredInfo.item.copy }}
                  </div>
                  <button
                    type="button"
                    class="btn btn-link btn-sm p-0 text-white text-decoration-none d-inline-flex align-items-center"
                    @click="philosophyStore.openModal(featuredInfo.item.no)"
                  >
                    <span>5대 핵심 가치관 보기</span>
                    <v-icon icon="mdi-arrow-right" size="15" class="ms-1" />
                  </button>
                </div>
              </CCol>

              <!-- 우측: 로그인 폼 -->
              <CCol lg="6">
                <CCardBody class="p-4 p-lg-5 text-body">
                  <!-- 모바일/태블릿 컴팩트 브랜드 스트립 -->
                  <div
                    class="d-lg-none mb-4 p-3 border-start border-3 border-primary bg-body-tertiary"
                  >
                    <div class="small fw-bold text-primary mb-1">
                      {{ philosophy.purpose_label }} · {{ philosophy.mission_label }}
                    </div>
                    <div class="fw-bold text-body mb-1">
                      {{ philosophy.purpose_headline }}
                    </div>
                    <button
                      type="button"
                      class="btn btn-link btn-sm p-0 text-decoration-none"
                      @click="philosophyStore.openModal(featuredInfo.item.no)"
                    >
                      {{ featuredInfo.badge }}: {{ featuredInfo.item.no }}
                      {{ featuredInfo.item.title }} 보기 ›
                    </button>
                  </div>

                  <LoginForm
                    v-if="formName === 'login'"
                    :loading="isSubmitting"
                    class="mb-3"
                    @on-submit="onSubmit"
                    @find-pass="findPass"
                  />

                  <FindPassword
                    v-else-if="formName === 'pass'"
                    :loading="isSubmitting"
                    @on-submit="passwordReset"
                    @to-login="toLogin"
                  />

                  <div class="mt-4 pt-3 border-top text-end">
                    <span class="me-2 small text-muted">시스템이 처음이신가요?</span>
                    <a
                      href="https://docs.dyibs.com/"
                      target="_blank"
                      rel="noopener noreferrer"
                      class="small text-decoration-none"
                    >
                      사용자 매뉴얼 보기
                    </a>
                  </div>
                </CCardBody>
              </CCol>
            </CRow>
          </CCard>
        </CCol>
      </CRow>
    </CContainer>

    <CompanyPhilosophyModal />
  </div>
</template>

<style scoped>
.brand-panel {
  background: linear-gradient(155deg, #132145 0%, #1d356b 55%, #274a96 100%);
}

.brand-line {
  display: inline-block;
  width: 18px;
  height: 2px;
  background-color: #93c5fd;
}

.brand-eyebrow {
  font-size: 0.72rem;
  letter-spacing: 0.16em;
  color: #bfdbfe;
}

.brand-lead,
.mission-copy {
  white-space: pre-line;
  line-height: 1.6;
}

.brand-lead {
  color: rgba(255, 255, 255, 0.85);
  font-size: 0.92rem;
}

.mission-card,
.featured-card {
  background-color: rgba(255, 255, 255, 0.08);
  border: 1px solid rgba(255, 255, 255, 0.16);
}
</style>
