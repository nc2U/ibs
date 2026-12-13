import { afterEach, describe, expect, it } from 'vitest'
import { defineComponent, ref } from 'vue'
import { mount, type VueWrapper } from '@vue/test-utils'
import CoreuiVue from '@coreui/vue'
import LedgerAccount from '@/components/LedgerAccount/Index.vue'
import type { AccountPicker } from '@/store/types/comLedger'

const sampleOptions: AccountPicker[] = [
  {
    value: 1,
    label: '[자산]',
    depth: 0,
    is_cate_only: true,
    direction: '입금',
    category: 'asset',
    parent: null,
    req_affiliate: false,
  },
  {
    value: 11,
    label: '보통예금',
    depth: 1,
    is_cate_only: false,
    direction: '입금',
    category: 'asset',
    parent: 1,
    req_affiliate: false,
  },
  {
    value: 21,
    label: '복리후생비',
    depth: 1,
    is_cate_only: false,
    direction: '출금',
    category: 'expense',
    parent: null,
    req_affiliate: false,
  },
]

describe('LedgerAccount Component Test', () => {
  const wrappers: VueWrapper[] = []

  afterEach(() => {
    while (wrappers.length > 0) {
      wrappers.pop()?.unmount()
    }
    document.body.innerHTML = ''
  })

  const mountWithOutside = (initialValue: number | null = null) => {
    const Host = defineComponent({
      components: { LedgerAccount },
      setup() {
        const selected = ref<number | null>(initialValue)
        const outsideStopCount = ref(0)
        return { selected, outsideStopCount, sampleOptions }
      },
      template: `
        <div>
          <div id="outside-area">외부 영역</div>
          <button
            id="outside-stop-btn"
            type="button"
            @click.stop="outsideStopCount++"
            @mousedown.stop
          >
            stopPropagation 외부 버튼
          </button>
          <LedgerAccount v-model="selected" :options="sampleOptions" />
        </div>
      `,
    })

    const wrapper = mount(Host, {
      attachTo: document.body,
      global: {
        plugins: [CoreuiVue],
      },
    })
    wrappers.push(wrapper)
    return wrapper
  }

  it('토글 클릭 시 드롭다운 메뉴가 열린다', async () => {
    const wrapper = mountWithOutside()
    expect(wrapper.find('.dropdown-menu').classes()).not.toContain('show')

    await wrapper.find('.dropdown-toggle').trigger('click')
    expect(wrapper.find('.dropdown-menu').classes()).toContain('show')
  })

  it('선택 가능한 계정을 클릭하면 modelValue가 갱신되고 드롭다운이 즉시 닫힌다', async () => {
    const wrapper = mountWithOutside()
    await wrapper.find('.dropdown-toggle').trigger('click')
    expect(wrapper.find('.dropdown-menu').classes()).toContain('show')

    const items = wrapper.findAll('.dropdown-item')
    await items[1].trigger('click') // 보통예금

    expect(wrapper.vm.selected).toBe(11)
    expect(wrapper.find('.dropdown-menu').classes()).not.toContain('show')
  })

  it('검색 입력창이나 카테고리 전용 항목 클릭 시에는 드롭다운이 닫히지 않는다', async () => {
    const wrapper = mountWithOutside()
    await wrapper.find('.dropdown-toggle').trigger('click')
    expect(wrapper.find('.dropdown-menu').classes()).toContain('show')

    const searchInput = wrapper.find('.search-container input')
    await searchInput.trigger('mousedown')
    await searchInput.trigger('click')
    expect(wrapper.find('.dropdown-menu').classes()).toContain('show')

    const categoryItem = wrapper.findAll('.dropdown-item')[0]
    await categoryItem.trigger('mousedown')
    await categoryItem.trigger('click')
    expect(wrapper.vm.selected).toBeNull()
    expect(wrapper.find('.dropdown-menu').classes()).toContain('show')
  })

  it('외부 영역(stopPropagation 포함) 클릭 및 계정 선택 후 재오픈 시 외부 클릭으로 닫힌다', async () => {
    const wrapper = mountWithOutside()

    // 1. 일반 외부 영역 클릭으로 닫힘
    await wrapper.find('.dropdown-toggle').trigger('click')
    expect(wrapper.find('.dropdown-menu').classes()).toContain('show')

    await wrapper.find('#outside-area').trigger('mousedown')
    await wrapper.find('#outside-area').trigger('mouseup')
    await wrapper.find('#outside-area').trigger('click')
    expect(wrapper.find('.dropdown-menu').classes()).not.toContain('show')

    // 2. 계정 선택 후 다시 열었을 때도 stopPropagation 외부 요소 클릭 시 닫힘
    await wrapper.find('.dropdown-toggle').trigger('click')
    await wrapper.findAll('.dropdown-item')[1].trigger('click')
    expect(wrapper.vm.selected).toBe(11)
    expect(wrapper.find('.dropdown-menu').classes()).not.toContain('show')

    await wrapper.find('.dropdown-toggle').trigger('click')
    expect(wrapper.find('.dropdown-menu').classes()).toContain('show')

    await wrapper.find('#outside-stop-btn').trigger('mousedown')
    await wrapper.find('#outside-stop-btn').trigger('mouseup')
    await wrapper.find('#outside-stop-btn').trigger('click')
    expect(wrapper.find('.dropdown-menu').classes()).not.toContain('show')
  })

  it('Escape 키 입력 시 드롭다운이 닫힌다', async () => {
    const wrapper = mountWithOutside()
    await wrapper.find('.dropdown-toggle').trigger('click')
    expect(wrapper.find('.dropdown-menu').classes()).toContain('show')

    await wrapper.find('.search-container input').trigger('keydown', { key: 'Escape' })
    expect(wrapper.find('.dropdown-menu').classes()).not.toContain('show')
  })
})
