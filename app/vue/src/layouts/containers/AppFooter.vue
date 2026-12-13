<script lang="ts" setup>
import { computed } from 'vue'
import { usePhilosophy } from '@/store/pinia/philosophy'

const philosophyStore = usePhilosophy()
const philosophy = computed(() => philosophyStore.philosophy)
const featuredInfo = computed(() => philosophyStore.featuredInfo)
</script>

<template>
  <CFooter class="mt-0">
    <div>
      <a href="/">dyIBS.com</a>
      <span class="ms-1">&copy; {{ new Date().getFullYear() }} Develop Inc.</span>
    </div>
    <div class="ms-auto d-flex align-items-center">
      <button
        type="button"
        class="btn btn-link btn-sm p-0 text-decoration-none text-body-secondary d-inline-flex align-items-center"
        @click="philosophyStore.openModal(featuredInfo.item.no)"
      >
        <span class="text-primary fw-bold me-2">{{ philosophy.purpose_label }}</span>
        <span class="fw-semibold text-body">{{ philosophy.purpose_headline }}</span>
        <span class="d-none d-md-inline ms-2 text-body-secondary">
          · {{ featuredInfo.item.no }} {{ featuredInfo.item.title }}
        </span>
        <v-icon icon="mdi-chevron-right" size="16" class="ms-1" />
      </button>
    </div>
  </CFooter>
</template>
