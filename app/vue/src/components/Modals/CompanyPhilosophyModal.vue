<script setup lang="ts">
import { computed } from 'vue'
import { useStore } from '@/store'
import { usePhilosophy } from '@/store/pinia/philosophy'

const store = useStore()
const isDark = computed(() => store.isDark)
const philosophyStore = usePhilosophy()
const philosophy = computed(() => philosophyStore.philosophy)
const featuredInfo = computed(() => philosophyStore.featuredInfo)
const activeNo = computed(() => philosophyStore.focusedValueNo || featuredInfo.value.item.no)
</script>

<template>
  <CModal
    size="lg"
    scrollable
    :visible="philosophyStore.isModalOpen"
    @close="philosophyStore.closeModal()"
    @keydown.esc="philosophyStore.closeModal()"
  >
    <CModalHeader class="border-bottom">
      <CModalTitle class="d-flex align-items-center text-body">
        <v-icon icon="mdi-compass-outline" color="primary" class="me-2" />
        <span class="fw-bold">기업 철학 및 핵심 가치관</span>
      </CModalTitle>
    </CModalHeader>

    <CModalBody class="p-4 philosophy-editorial" :class="{ 'is-dark': isDark }">
      <!-- 1. PURPOSE (목적) -->
      <section class="mb-5">
        <div class="d-flex align-items-center mb-3">
          <span class="accent-bar me-2" />
          <span class="section-eyebrow text-primary fw-bold">{{ philosophy.purpose_label }}</span>
          <span class="ms-2 fw-bold text-body">· {{ philosophy.purpose_title }}</span>
        </div>
        <p class="purpose-lead text-body-secondary mb-2">
          {{ philosophy.purpose_lead }}
        </p>
        <h4 class="fw-bold text-body mb-0">
          {{ philosophy.purpose_headline }}
        </h4>
      </section>

      <!-- 2. MISSION 2035 (사명) -->
      <section class="mission-box p-4 mb-5">
        <div class="d-flex align-items-center justify-content-between mb-3">
          <div class="d-flex align-items-center">
            <span class="section-eyebrow text-primary fw-bold">
              {{ philosophy.mission_label }}
            </span>
            <span class="ms-2 fw-bold text-body">· {{ philosophy.mission_title }}</span>
          </div>
          <span class="badge mission-badge">
            {{ philosophy.mission_badge }}
          </span>
        </div>
        <h5 class="mission-headline fw-bold text-body mb-0">
          {{ philosophy.mission_headline }}
        </h5>
      </section>

      <!-- 3. CORE VALUES (5대 핵심 가치관) -->
      <section>
        <div class="d-flex align-items-center mb-4">
          <span class="accent-bar me-2" />
          <span class="section-eyebrow text-primary fw-bold">{{ philosophy.values_label }}</span>
          <span class="ms-2 fw-bold text-body">· {{ philosophy.values_title }}</span>
        </div>

        <div class="d-flex flex-column gap-4">
          <article
            v-for="item in philosophy.core_values"
            :key="item.no"
            class="value-item px-3 py-2"
            :class="{ 'value-item-active': item.no === activeNo }"
          >
            <div class="d-flex flex-wrap align-items-center justify-content-between gap-2 mb-2">
              <div class="d-flex align-items-center flex-wrap gap-2">
                <span class="text-primary fw-bold">{{ item.no }}</span>
                <span class="fw-bold text-body">{{ item.title }}</span>
                <span class="text-body-secondary small text-uppercase">
                  · {{ item.sub || item.en }}
                </span>
              </div>
              <span
                v-if="item.no === featuredInfo.item.no"
                class="badge featured-badge"
              >
                {{ featuredInfo.badge }}
              </span>
            </div>

            <div class="fw-bold text-body fs-6 mb-2">
              {{ item.copy }}
            </div>

            <p class="value-desc text-body-secondary mb-0">
              {{ item.desc }}
            </p>

            <blockquote v-if="item.quote" class="value-quote mt-3 mb-0 ps-3 py-2">
              “{{ item.quote }}”
            </blockquote>
          </article>
        </div>
      </section>
    </CModalBody>

    <CModalFooter class="border-top">
      <CButton color="secondary" variant="outline" @click="philosophyStore.closeModal()">
        닫기
      </CButton>
    </CModalFooter>
  </CModal>
</template>

<style scoped>
.accent-bar {
  display: inline-block;
  width: 16px;
  height: 2px;
  background-color: var(--cui-primary, #3f7cff);
}

.section-eyebrow {
  font-size: 0.72rem;
  letter-spacing: 0.16em;
}

.purpose-lead,
.mission-headline,
.value-desc {
  white-space: pre-line;
  line-height: 1.7;
}

.mission-box {
  background-color: #f8faff;
  border: 1px solid #e2e8f0;
}

.is-dark .mission-box {
  background-color: rgba(24, 25, 36, 0.48);
  border-color: rgba(255, 255, 255, 0.12);
}

.mission-badge {
  background-color: rgba(100, 116, 139, 0.14);
  color: #475569;
}

.is-dark .mission-badge {
  background-color: rgba(255, 255, 255, 0.12);
  color: rgba(255, 255, 255, 0.82);
}

.featured-badge {
  background-color: rgba(63, 124, 255, 0.12);
  color: #2563eb;
}

.is-dark .featured-badge {
  background-color: rgba(91, 142, 255, 0.22);
  color: #93c5fd;
}

.value-item {
  border-left: 2px solid #e2e8f0;
}

.is-dark .value-item {
  border-left-color: rgba(255, 255, 255, 0.14);
}

.value-item-active {
  border-left: 3px solid var(--cui-primary, #3f7cff);
  background-color: #f8faff;
}

.is-dark .value-item-active {
  background-color: rgba(24, 25, 36, 0.42);
  border-left-color: var(--cui-primary, #5b8eff);
}

.value-quote {
  border-left: 2px solid var(--cui-primary, #3f7cff);
  background-color: rgba(63, 124, 255, 0.04);
  font-style: italic;
  font-size: 0.88rem;
  color: var(--cui-secondary-color, #475569);
}

.is-dark .value-quote {
  background-color: rgba(24, 25, 36, 0.36);
  border-left-color: var(--cui-primary, #5b8eff);
  color: rgba(255, 255, 255, 0.78);
}
</style>
