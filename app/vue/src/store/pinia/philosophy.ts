import api from '@/api'
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import {
  DEFAULT_COMPANY_PHILOSOPHY,
  getDailyCoreValueIndex,
  type CompanyPhilosophy,
  type CoreValueItem,
} from '@/store/types/philosophy'

export interface FeaturedValueInfo {
  item: CoreValueItem
  isPinned: boolean
  badge: string
}

export const usePhilosophy = defineStore('philosophy', () => {
  const philosophy = ref<CompanyPhilosophy>({
    ...DEFAULT_COMPANY_PHILOSOPHY,
    core_values: [...DEFAULT_COMPANY_PHILOSOPHY.core_values],
  })
  const isLoaded = ref(false)
  const isModalOpen = ref(false)
  const focusedValueNo = ref<string | null>(null)

  const getFeaturedInfo = (date: Date = new Date()): FeaturedValueInfo => {
    const values =
      philosophy.value.core_values?.length > 0
        ? philosophy.value.core_values
        : DEFAULT_COMPANY_PHILOSOPHY.core_values

    const pinnedNo = philosophy.value.highlighted_value_no?.trim()
    if (pinnedNo) {
      const pinned = values.find(v => v.no === pinnedNo)
      if (pinned) {
        return { item: pinned, isPinned: true, badge: '이달의 핵심가치' }
      }
    }

    const idx = getDailyCoreValueIndex(values.length, date)
    return { item: values[idx], isPinned: false, badge: '오늘의 핵심가치' }
  }

  const featuredInfo = computed<FeaturedValueInfo>(() => getFeaturedInfo())

  const fetchPhilosophy = async (force = false) => {
    if (isLoaded.value && !force) return philosophy.value
    try {
      const res = await api.get('/company-philosophy/current/', {
        hideProgress: true,
        skipErrorInterceptor: true,
      } as never)
      if (res?.data && Array.isArray(res.data.core_values) && res.data.core_values.length > 0) {
        philosophy.value = res.data as CompanyPhilosophy
        isLoaded.value = true
      }
    } catch {
      // API 미연결·오류 시 기본 기업 철학 데이터 유지
    }
    return philosophy.value
  }

  const openModal = (valueNo?: string) => {
    focusedValueNo.value = valueNo ?? featuredInfo.value.item.no
    isModalOpen.value = true
  }

  const closeModal = () => {
    isModalOpen.value = false
  }

  return {
    philosophy,
    isLoaded,
    isModalOpen,
    focusedValueNo,
    featuredInfo,
    getFeaturedInfo,
    fetchPhilosophy,
    openModal,
    closeModal,
  }
})
