<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { usePhilosophy } from '@/store/pinia/philosophy'
import WidgetWrapper from '../WidgetWrapper.vue'

defineProps<{
  widgetId: string
  title: string
  icon?: string
}>()

const philosophyStore = usePhilosophy()
const manualOffset = ref(0)

const values = computed(() => philosophyStore.philosophy.core_values)
const featuredInfo = computed(() => philosophyStore.featuredInfo)

const baseIndex = computed(() => {
  const idx = values.value.findIndex(v => v.no === featuredInfo.value.item.no)
  return idx >= 0 ? idx : 0
})

const currentIndex = computed(() => {
  const len = values.value.length
  if (len === 0) return 0
  return (((baseIndex.value + manualOffset.value) % len) + len) % len
})

const currentItem = computed(() => values.value[currentIndex.value] ?? featuredInfo.value.item)
const currentBadge = computed(() =>
  manualOffset.value === 0 ? featuredInfo.value.badge : '핵심 가치관',
)

const prevValue = () => {
  manualOffset.value -= 1
}

const nextValue = () => {
  manualOffset.value += 1
}

onMounted(() => {
  philosophyStore.fetchPhilosophy()
})
</script>

<template>
  <WidgetWrapper
    :widget-id="widgetId"
    :title="title"
    :icon="icon"
    refreshable
    @refresh="nextValue"
  >
    <div class="philosophy-widget d-flex flex-column justify-content-between h-100">
      <div class="row g-3 align-items-stretch flex-grow-1">
        <!-- 좌측: 목적 & 사명 -->
        <div class="col-12 col-md-5 d-flex flex-column justify-content-between border-md-end pe-md-3">
          <div>
            <div class="eyebrow text-primary fw-bold mb-1">
              {{ philosophyStore.philosophy.purpose_label }} ·
              {{ philosophyStore.philosophy.purpose_title }}
            </div>
            <div class="text-body fw-bold fs-6">
              {{ philosophyStore.philosophy.purpose_headline }}
            </div>
          </div>

          <div class="mt-3 pt-2 border-top">
            <div class="eyebrow text-body-secondary fw-bold mb-1">
              {{ philosophyStore.philosophy.mission_label }}
            </div>
            <div class="mission-copy text-body-secondary small fw-semibold">
              {{ philosophyStore.philosophy.mission_headline }}
            </div>
          </div>
        </div>

        <!-- 우측: 오늘/이달의 핵심 가치관 로테이션 -->
        <div class="col-12 col-md-7 d-flex flex-column justify-content-between ps-md-3">
          <div>
            <div class="d-flex align-items-center justify-content-between mb-2">
              <div class="d-flex align-items-center gap-2">
                <span class="badge bg-primary-subtle text-primary fw-bold">
                  {{ currentBadge }}
                </span>
                <span class="fw-bold text-primary small">{{ currentItem.no }}</span>
                <span class="fw-bold text-body small">{{ currentItem.title }}</span>
              </div>
              <span class="text-body-secondary small text-uppercase d-none d-sm-inline">
                {{ currentItem.en }}
              </span>
            </div>

            <div class="fw-bold text-body fs-6 mb-1">
              {{ currentItem.copy }}
            </div>
            <div class="text-body-secondary small line-clamp-2">
              {{ currentItem.quote || currentItem.desc }}
            </div>
          </div>

          <div class="d-flex align-items-center justify-content-between mt-3 pt-2 border-top">
            <div class="d-flex align-items-center gap-1">
              <v-btn icon size="x-small" variant="text" aria-label="이전 가치관" @click="prevValue">
                <v-icon icon="mdi-chevron-left" size="18" />
              </v-btn>
              <span class="text-body-secondary small">
                {{ currentIndex + 1 }} / {{ values.length }}
              </span>
              <v-btn icon size="x-small" variant="text" aria-label="다음 가치관" @click="nextValue">
                <v-icon icon="mdi-chevron-right" size="18" />
              </v-btn>
            </div>

            <v-btn
              size="x-small"
              variant="tonal"
              color="primary"
              @click="philosophyStore.openModal(currentItem.no)"
            >
              전문 보기
              <v-icon icon="mdi-arrow-right" size="14" class="ms-1" />
            </v-btn>
          </div>
        </div>
      </div>
    </div>
  </WidgetWrapper>
</template>

<style scoped>
.eyebrow {
  font-size: 0.7rem;
  letter-spacing: 0.14em;
}

.mission-copy {
  white-space: pre-line;
  line-height: 1.45;
}

.line-clamp-2 {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  white-space: pre-line;
}

@media (min-width: 768px) {
  .border-md-end {
    border-right: 1px solid var(--cui-border-color, #dee2e6);
  }
}
</style>
