import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import api from '@/api'
import { usePhilosophy } from '@/store/pinia/philosophy'
import {
  DEFAULT_COMPANY_PHILOSOPHY,
  getDailyCoreValueIndex,
} from '@/store/types/philosophy'

vi.mock('@/api', () => ({
  default: {
    get: vi.fn(),
  },
}))

describe('usePhilosophy', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('초기 기본값으로 목적, Mission 2035, 5대 핵심 가치관을 제공한다', () => {
    const store = usePhilosophy()
    expect(store.philosophy.purpose_label).toBe('PURPOSE')
    expect(store.philosophy.purpose_headline).toBe('사람과 도시의 가치를 높인다.')
    expect(store.philosophy.mission_label).toBe('MISSION 2035')
    expect(store.philosophy.core_values).toHaveLength(5)
    expect(store.philosophy.core_values.map(v => v.title)).toEqual([
      '존중',
      '혁신',
      '미래가치',
      '신뢰',
      '품격',
    ])
  })

  it('getDailyCoreValueIndex는 날짜 기준으로 결정적 로테이션한다', () => {
    expect(getDailyCoreValueIndex(5, new Date(2026, 0, 1))).toBe(0)
    expect(getDailyCoreValueIndex(5, new Date(2026, 0, 2))).toBe(1)
    expect(getDailyCoreValueIndex(5, new Date(2026, 0, 5))).toBe(4)
    expect(getDailyCoreValueIndex(5, new Date(2026, 0, 6))).toBe(0)
    expect(getDailyCoreValueIndex(0, new Date(2026, 0, 1))).toBe(0)
  })

  it('highlighted_value_no가 비어있으면 오늘의 핵심가치, 지정되면 이달의 핵심가치를 고정 반환한다', () => {
    const store = usePhilosophy()
    const autoInfo = store.getFeaturedInfo(new Date(2026, 0, 2))
    expect(autoInfo.isPinned).toBe(false)
    expect(autoInfo.badge).toBe('오늘의 핵심가치')
    expect(autoInfo.item.no).toBe('02')

    store.philosophy.highlighted_value_no = '04'
    const pinnedInfo = store.getFeaturedInfo(new Date(2026, 0, 2))
    expect(pinnedInfo.isPinned).toBe(true)
    expect(pinnedInfo.badge).toBe('이달의 핵심가치')
    expect(pinnedInfo.item.no).toBe('04')
    expect(pinnedInfo.item.title).toBe('신뢰')
  })

  it('fetchPhilosophy 성공 시 서버 데이터를 반영하고, 실패 시 기본값을 유지한다', async () => {
    const store = usePhilosophy()
    vi.mocked(api.get).mockRejectedValueOnce(new Error('network error'))

    await store.fetchPhilosophy()
    expect(store.isLoaded).toBe(false)
    expect(store.philosophy.purpose_headline).toBe(
      DEFAULT_COMPANY_PHILOSOPHY.purpose_headline,
    )

    vi.mocked(api.get).mockResolvedValueOnce({
      data: {
        ...DEFAULT_COMPANY_PHILOSOPHY,
        pk: 7,
        highlighted_value_no: '03',
        purpose_headline: '갱신된 기업 목적',
      },
    } as never)

    await store.fetchPhilosophy(true)
    expect(api.get).toHaveBeenCalledWith(
      '/company-philosophy/current/',
      expect.objectContaining({ hideProgress: true, skipErrorInterceptor: true }),
    )
    expect(store.isLoaded).toBe(true)
    expect(store.philosophy.purpose_headline).toBe('갱신된 기업 목적')
    expect(store.featuredInfo.isPinned).toBe(true)
    expect(store.featuredInfo.item.no).toBe('03')
  })

  it('openModal과 closeModal로 모달 상태 및 포커스 가치관 번호를 제어한다', () => {
    const store = usePhilosophy()
    expect(store.isModalOpen).toBe(false)

    store.openModal('05')
    expect(store.isModalOpen).toBe(true)
    expect(store.focusedValueNo).toBe('05')

    store.closeModal()
    expect(store.isModalOpen).toBe(false)
  })
})
