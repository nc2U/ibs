import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import CoreuiVue from '@coreui/vue'

import AppFooter from '@/layouts/containers/AppFooter.vue'
import { usePhilosophy } from '@/store/pinia/philosophy'

describe('AppFooter Component Test', () => {
  it('footer exists & 2 divs check', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)

    const wrapper = mount(AppFooter, {
      global: {
        plugins: [pinia, CoreuiVue],
        stubs: {
          'v-icon': true,
        },
      },
    })

    expect(wrapper.find('.footer').exists()).toBeTruthy()
    expect(wrapper.find('.footer').findAll('div')).toHaveLength(2)

    const philosophyStore = usePhilosophy()
    expect(philosophyStore.isModalOpen).toBe(false)

    await wrapper.find('button').trigger('click')
    expect(philosophyStore.isModalOpen).toBe(true)
  })
})
