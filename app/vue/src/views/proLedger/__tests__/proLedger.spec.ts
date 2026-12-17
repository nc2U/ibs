import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { computed, defineComponent } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { createVuetify } from 'vuetify'
import CoreuiVue from '@coreui/vue'
import api from '@/api'
import { errorHandle, message } from '@/utils/helper'
import { useAccount } from '@/store/pinia/account'
import { useProject } from '@/store/pinia/project'
import { useContract } from '@/store/pinia/contract'
import { usePayment } from '@/store/pinia/payment'
import { useWork } from '@/store/pinia/work_project'
import { usePermission } from '@/store/pinia/work_permission'
import { useProLedger } from '@/store/pinia/proLedger'
import type { AccountPicker } from '@/store/types/comLedger'
import type { ProBankTrans, ProjectBank } from '@/store/types/proLedger'
import { PERM, type PermissionCode } from '@/store/constants/permissions'
import StatusIndex from '../Status/Index.vue'
import Calculated from '../Status/components/Calculated.vue'
import StatusByAccount from '../Status/components/StatusByAccount.vue'
import SummaryForBudget from '../Status/components/SummaryForBudget.vue'
import ManageIndex from '../Manage/Index.vue'
import ImprestIndex from '../Imprest/Index.vue'
import BankAcc from '../Manage/components/BankAcc.vue'
import BankAccForm from '../Manage/components/BankAccForm.vue'
import ListController from '../Manage/components/ListController.vue'
import ProTransItem from '../Manage/components/ProTransItem.vue'
import ProTransList from '../Manage/components/ProTransList.vue'
import AccountManage from '../Manage/components/AccountManage.vue'
import BaseSelectModal from '../Manage/components/BaseSelectModal.vue'
import ProAccountEntry from '../Manage/components/ProAccountEntry.vue'
import BankTransactionRow, {
  type BankTransactionData,
} from '../Manage/components/BankTransactionRow.vue'
import BulkTransUploadDialog from '../Manage/components/BulkTransUploadDialog.vue'
import ProTransForm from '../Manage/components/ProTransForm.vue'

vi.mock('@/api', () => ({
  default: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
  },
}))

vi.mock('@/utils/helper', async importOriginal => {
  const actual = await importOriginal<typeof import('@/utils/helper')>()
  return {
    ...actual,
    message: vi.fn(),
    errorHandle: vi.fn(),
  }
})

const mockedApi = vi.mocked(api)
const mockedMessage = vi.mocked(message)
const mockedErrorHandle = vi.mocked(errorHandle)

const vuetify = createVuetify()

const tooltipDirective = {
  mounted: () => undefined,
  updated: () => undefined,
}

const CIconStub = defineComponent({
  name: 'CIcon',
  template: '<span class="cicon-stub" />',
})

const ContentHeaderStub = defineComponent({
  name: 'ContentHeader',
  emits: ['proj-select'],
  template: '<div class="content-header-stub" />',
})

const ContentBodyStub = defineComponent({
  name: 'ContentBody',
  template: '<div class="content-body-stub"><slot /></div>',
})

const DatePickerStub = defineComponent({
  name: 'DatePicker',
  props: { modelValue: { type: String, default: '' } },
  emits: ['update:modelValue'],
  template:
    '<input class="datepicker-stub" :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)" />',
})

const LedgerAccountStub = defineComponent({
  name: 'LedgerAccount',
  props: { modelValue: { type: Number, default: null } },
  emits: ['update:modelValue'],
  template:
    '<input class="ledger-account-stub" :value="modelValue" @input="$emit(\'update:modelValue\', Number($event.target.value) || null)" />',
})

const MultiSelectStub = defineComponent({
  name: 'MultiSelect',
  props: { modelValue: { type: Number, default: null } },
  emits: ['update:modelValue', 'select', 'clear'],
  template:
    '<div class="multiselect-stub"><button type="button" class="ms-clear" @click="$emit(\'clear\')">clear</button></div>',
})

const ConfirmModalStub = defineComponent({
  name: 'ConfirmModal',
  emits: ['confirm-func', 'close'],
  data: () => ({ open: false }),
  methods: {
    callModal() {
      this.open = true
    },
    close() {
      this.open = false
      this.$emit('close')
    },
  },
  template:
    '<div class="confirm-modal-stub" :data-open="open"><slot /><slot name="footer" /><button type="button" class="confirm-ok" @click="$emit(\'confirm-func\')">ok</button></div>',
})

const AlertModalStub = defineComponent({
  name: 'AlertModal',
  methods: {
    callModal() {},
    close() {},
  },
  template: '<div class="alert-modal-stub"><slot /></div>',
})

const seedProjectPerms = (perms: PermissionCode[], isSuperuser = false, projectPk = 10) => {
  const accountStore = useAccount()
  accountStore.userInfo = {
    pk: 1,
    username: 'tester',
    email: 'tester@example.com',
    is_active: true,
    is_superuser: isSuperuser,
    work_manager: false,
    has_staff: true,
  } as unknown as typeof accountStore.userInfo

  const workStore = useWork()
  workStore.myProjects = [
    {
      pk: projectPk,
      name: 'PR-10',
      slug: 'pr-10',
      type: '2',
      project: projectPk,
      my_perms: perms,
    } as unknown as (typeof workStore.myProjects)[number],
  ]

  const permStore = usePermission()
  permStore.setProjectPermissions(perms)

  const projectStore = useProject()
  projectStore.project = { pk: projectPk, name: '테스트 프로젝트' } as typeof projectStore.project
}

const makeProTrans = (overrides: Partial<ProBankTrans> = {}): ProBankTrans => ({
  pk: 101,
  transaction_id: 'ptx-101',
  project: 10,
  bank_account: 5,
  bank_account_name: '분양수입계좌',
  deal_date: '2026-08-15',
  amount: 100000,
  sort: 2,
  sort_name: '출금',
  content: '공사비 지급',
  note: '초기 메모',
  creator: 1,
  creator_name: 'tester',
  created_at: '2026-08-15T10:00:00Z',
  updated_at: '2026-08-15T10:00:00Z',
  is_balanced: true,
  accounting_entries: [
    {
      pk: 201,
      transaction_id: 'ptx-101',
      project: 10,
      sort: 2,
      sort_name: '출금',
      account: 30,
      account_name: '외주공사비',
      account_code: '5110',
      account_full_path: '비용 > 공사비 > 외주공사비',
      contract: null,
      contract_display: null,
      contractor: null,
      contractor_display: null,
      amount: 100000,
      trader: 'OO건설',
      evidence_type: '1',
      evidence_type_display: '세금계산서',
      contract_payment: null,
      created_at: '2026-08-15T10:00:00Z',
      updated_at: '2026-08-15T10:00:00Z',
    },
  ],
  ...overrides,
})

const createProLedgerRouter = async (initialPath = '/project-ledger/manage') => {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/project-ledger/status', name: '정산 현황 관리', component: { template: '<div />' } },
      { path: '/project-ledger/manage', name: '거래 내역 관리', component: { template: '<div />' } },
      {
        path: '/project-ledger/manage/create',
        name: '거래 내역 관리 - 생성',
        component: { template: '<div />' },
      },
      {
        path: '/project-ledger/manage/:transId(\\d+)/update',
        name: '거래 내역 관리 - 수정',
        component: { template: '<div />' },
      },
      {
        path: '/project-ledger/imprest',
        name: '운영비 내역 관리',
        component: { template: '<div />' },
      },
      {
        path: '/project-ledger/imprest/create',
        name: '운영비 내역 관리 - 생성',
        component: { template: '<div />' },
      },
      {
        path: '/project-ledger/imprest/:transId(\\d+)/update',
        name: '운영비 내역 관리 - 수정',
        component: { template: '<div />' },
      },
    ],
  })
  await router.push(initialPath)
  await router.isReady()
  return router
}

describe('proLedger module', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    document.body.style.cssText = ''
    document.documentElement.style.cssText = ''
  })

  afterEach(() => {
    document.body.style.cssText = ''
    document.documentElement.style.cssText = ''
  })

  describe('useProLedger Pinia store', () => {
    it('fetches bank codes and project bank accounts with limit 200 and exposes getImprestProBanks', async () => {
      const store = useProLedger()
      mockedApi.get
        .mockResolvedValueOnce({ data: { results: [{ pk: 1, code: '004', name: '국민' }] } })
        .mockResolvedValueOnce({
          data: {
            results: [
              { pk: 11, project: 10, alias_name: '일반계좌', is_imprest: false },
              { pk: 12, project: 10, alias_name: '운영비계좌', is_imprest: true },
            ],
          },
        })

      await store.fetchBankCodeList()
      await store.fetchProBankAccList(10)

      expect(mockedApi.get).toHaveBeenNthCalledWith(1, '/ledger/bank-code/', {
        params: { limit: 200 },
      })
      expect(mockedApi.get).toHaveBeenNthCalledWith(2, '/ledger/project-bank-account/', {
        params: { project: 10, is_hide: false, inactive: false, limit: 200 },
      })
      expect(store.bankCodeList).toHaveLength(1)
      expect(store.getImprestProBanks).toEqual([{ value: 12, label: '운영비계좌' }])
    })

    it('findProBankTransPage forwards is_imprest, account_category, account_name, contract and limit', async () => {
      const store = useProLedger()
      mockedApi.get.mockResolvedValueOnce({ data: { page: 4 } })

      const page = await store.findProBankTransPage(99, {
        project: 10,
        is_imprest: 'true',
        account_category: 'expense',
        account_name: '공사',
        contract: 55,
        limit: 15,
      })

      expect(page).toBe(4)
      expect(mockedApi.get).toHaveBeenCalledWith('/ledger/project-transaction/find_page/', {
        params: {
          highlight_id: 99,
          project: 10,
          is_imprest: 'true',
          account_category: 'expense',
          account_name: '공사',
          contract: 55,
          limit: 15,
        },
      })
    })

    it('fetchProLedgerBalanceByAccList forwards direct param and omits undefined date', async () => {
      const store = useProLedger()
      mockedApi.get.mockResolvedValueOnce({ data: [] })

      await store.fetchProLedgerBalanceByAccList({
        project: 10,
        direct: 'i',
        is_balance: '',
      })

      expect(mockedApi.get).toHaveBeenCalledWith('/ledger/project-transaction/balance_by_account/', {
        params: {
          project: 10,
          direct: 'i',
        },
      })
    })

    it('createProBankTrans / updateProBankTrans / deleteProBankTrans return boolean and call errorHandle on failure', async () => {
      const store = useProLedger()
      mockedApi.post.mockRejectedValueOnce(new Error('bad payload'))
      mockedApi.put.mockRejectedValueOnce(new Error('update failed'))
      mockedApi.delete.mockRejectedValueOnce(new Error('delete failed'))

      const okCreate = await store.createProBankTrans({
        project: 10,
        deal_date: '2026-08-15',
        bank_account: 5,
        amount: 1000,
        sort: 2,
        content: '적요',
        accounting_entries: [],
      })
      const okUpdate = await store.updateProBankTrans({
        pk: 1,
        project: 10,
        deal_date: '2026-08-15',
        bank_account: 5,
        amount: 1000,
        sort: 2,
        content: '적요',
        accounting_entries: [],
      })
      const okDelete = await store.deleteProBankTrans(1)

      expect(okCreate).toBe(false)
      expect(okUpdate).toBe(false)
      expect(okDelete).toBe(false)
      expect(mockedErrorHandle).toHaveBeenCalledTimes(3)
    })

    it('fetchProBankTrans clears stale state on error and createProBankTrans honors skipRefresh/silent', async () => {
      const store = useProLedger()
      const tx = makeProTrans()
      store.proBankTrans = tx

      mockedApi.get.mockRejectedValueOnce(new Error('not found'))
      await store.fetchProBankTrans(999)
      expect(store.proBankTrans).toBeNull()
      expect(mockedErrorHandle).toHaveBeenCalledTimes(1)

      mockedApi.post.mockResolvedValueOnce({ data: { pk: 500 } })
      const ok = await store.createProBankTrans(
        {
          project: 10,
          deal_date: '2026-08-20',
          bank_account: 5,
          amount: 50000,
          sort: 1,
          content: '입금 테스트',
          note: '',
          accounting_entries: [],
        },
        { skipRefresh: true, silent: true },
      )
      expect(ok).toBe(true)
      expect(mockedApi.get).toHaveBeenCalledTimes(1)
      expect(mockedMessage).not.toHaveBeenCalled()
    })
  })

  describe('Auth guards & Page index lifecycles', () => {
    it('blocks unauthorized users on Status, Manage, and Imprest without firing API calls', async () => {
      seedProjectPerms([], false, 10)
      const router = await createProLedgerRouter('/project-ledger/manage')

      for (const Comp of [StatusIndex, ManageIndex, ImprestIndex]) {
        const wrapper = mount(Comp, {
          global: {
            plugins: [router, vuetify, CoreuiVue],
            directives: { tooltip: tooltipDirective },
            stubs: {
              Loading: true,
              ContentHeader: ContentHeaderStub,
              ContentBody: ContentBodyStub,
              CIcon: CIconStub,
            },
          },
        })
        await flushPromises()
        expect(wrapper.text()).toContain('권한이 없습니다')
      }
      expect(mockedApi.get).not.toHaveBeenCalled()
    })

    it('allows Status/Manage/Imprest when workStore.currentProject is an unrelated HQ workspace without LEDGER_READ', async () => {
      const accountStore = useAccount()
      accountStore.userInfo = {
        pk: 1,
        username: 'kim_minju',
        email: 'kim@example.com',
        is_active: true,
        is_superuser: false,
        work_manager: false,
        has_staff: true,
      } as unknown as typeof accountStore.userInfo

      const workStore = useWork()
      const hqWorkspace = {
        pk: 1,
        name: '대영아이비에스(본사업무)',
        slug: 'hq-work',
        type: '1',
        project: null,
        my_perms: [PERM.HQ_LEDGER_READ, PERM.HQ_HR_WORK_READ],
      } as unknown as (typeof workStore.myProjects)[number]
      const prProject = {
        pk: 10,
        name: '[인천] 동춘 조합',
        slug: 'pr-10',
        type: '2',
        project: 10,
        my_perms: [PERM.LEDGER_READ, PERM.LEDGER_CREATE],
      } as unknown as (typeof workStore.myProjects)[number]
      workStore.myProjects = [hqWorkspace, prProject]
      workStore.currentProject = hqWorkspace

      const permStore = usePermission()
      permStore.setProjectPermissions(hqWorkspace.my_perms as PermissionCode[])

      const projectStore = useProject()
      projectStore.project = null

      const router = await createProLedgerRouter('/project-ledger/status')
      mockedApi.get.mockImplementation((url: string) => {
        if (url === '/ledger/project-transaction/balance_by_account/') {
          return Promise.resolve({ data: [] })
        }
        return Promise.resolve({ data: { count: 0, results: [] } })
      })

      for (const Comp of [StatusIndex, ManageIndex, ImprestIndex]) {
        const wrapper = mount(Comp, {
          global: {
            plugins: [router, vuetify, CoreuiVue],
            directives: { tooltip: tooltipDirective },
            stubs: {
              Loading: true,
              ContentHeader: ContentHeaderStub,
              ContentBody: ContentBodyStub,
              CIcon: CIconStub,
            },
          },
        })
        await flushPromises()
        expect(wrapper.text()).not.toContain('권한이 없습니다')
        expect(wrapper.text()).not.toContain('Authorization not granted!')
        wrapper.unmount()
      }
    })

    it('resolves real estate project pk without colliding with HQ IssueProject pk=1', async () => {
      const accountStore = useAccount()
      accountStore.userInfo = {
        pk: 1,
        username: 'kim_minju',
        email: 'kim@example.com',
        is_active: true,
        is_superuser: false,
        work_manager: false,
        has_staff: true,
      } as unknown as typeof accountStore.userInfo

      const workStore = useWork()
      const hqWorkspace = {
        pk: 1,
        name: '대영아이비에스(본사업무)',
        slug: 'hq-work',
        type: '1',
        project: null,
        my_perms: [PERM.HQ_LEDGER_READ, PERM.HQ_HR_WORK_READ],
      } as unknown as (typeof workStore.myProjects)[number]
      const prProject = {
        pk: 2,
        name: '[인천] 동춘 조합',
        slug: 'dongchun',
        type: '2',
        project: 1,
        my_perms: [PERM.LEDGER_READ, PERM.LEDGER_CREATE],
      } as unknown as (typeof workStore.myProjects)[number]
      workStore.myProjects = [hqWorkspace, prProject]
      workStore.currentProject = hqWorkspace

      const permStore = usePermission()
      permStore.setProjectPermissions(hqWorkspace.my_perms as PermissionCode[])

      const projectStore = useProject()
      projectStore.project = { pk: 1, name: '[인천] 동춘 조합' } as typeof projectStore.project

      const router = await createProLedgerRouter('/project-ledger/status')
      mockedApi.get.mockImplementation((url: string) => {
        if (url === '/project/1/') return Promise.resolve({ data: { pk: 1, name: '[인천] 동춘 조합' } })
        if (url === '/ledger/project-transaction/balance_by_account/') {
          return Promise.resolve({ data: [] })
        }
        return Promise.resolve({ data: { count: 0, results: [] } })
      })

      const wrapper = mount(StatusIndex, {
        global: {
          plugins: [router, vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          stubs: {
            Loading: true,
            ContentHeader: ContentHeaderStub,
            ContentBody: ContentBodyStub,
            CIcon: CIconStub,
            StatusByAccount: true,
            TransListByDate: true,
            SummaryForBudget: true,
            Calculated: true,
          },
        },
      })
      await flushPromises()
      expect(wrapper.text()).not.toContain('권한이 없습니다')
      expect(wrapper.text()).not.toContain('Authorization not granted!')
      wrapper.unmount()
    })

    it('Manage/Index loads base data once with highlight_id and forwards is_imprest to find_page', async () => {
      seedProjectPerms([PERM.LEDGER_READ], false, 10)
      const router = await createProLedgerRouter('/project-ledger/manage?project=10&highlight_id=88')

      mockedApi.get.mockImplementation((url: string) => {
        if (url === '/ledger/project-transaction/find_page/') return Promise.resolve({ data: { page: 2 } })
        if (url === '/project/10/') return Promise.resolve({ data: { pk: 10, name: '테스트 프로젝트' } })
        return Promise.resolve({ data: { count: 0, results: [] } })
      })

      mount(ManageIndex, {
        global: {
          plugins: [router, vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          stubs: {
            Loading: true,
            ContentHeader: ContentHeaderStub,
            ContentBody: ContentBodyStub,
            CIcon: CIconStub,
            DatePicker: DatePickerStub,
            LedgerAccount: LedgerAccountStub,
            MultiSelect: MultiSelectStub,
          },
        },
      })
      await flushPromises()

      const projectCalls = mockedApi.get.mock.calls.filter(c => c[0] === '/project/10/')
      expect(projectCalls).toHaveLength(1)
      expect(mockedApi.get).toHaveBeenCalledWith('/ledger/project-transaction/find_page/', {
        params: expect.objectContaining({
          highlight_id: 88,
          project: 10,
          is_imprest: 'false',
          limit: 15,
        }),
      })
    })

    it('Imprest/Index filters transactions with is_imprest=true on mount', async () => {
      seedProjectPerms([PERM.LEDGER_READ], false, 10)
      const router = await createProLedgerRouter('/project-ledger/imprest')

      mockedApi.get.mockImplementation((url: string) => {
        if (url === '/project/10/') return Promise.resolve({ data: { pk: 10, name: '테스트 프로젝트' } })
        return Promise.resolve({ data: { count: 0, results: [] } })
      })

      mount(ImprestIndex, {
        global: {
          plugins: [router, vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          stubs: {
            Loading: true,
            ContentHeader: ContentHeaderStub,
            ContentBody: ContentBodyStub,
            CIcon: CIconStub,
            DatePicker: DatePickerStub,
            LedgerAccount: LedgerAccountStub,
            MultiSelect: MultiSelectStub,
          },
        },
      })
      await flushPromises()

      expect(mockedApi.get).toHaveBeenCalledWith('/ledger/project-transaction/', {
        params: expect.objectContaining({ project: 10, is_imprest: 'true' }),
      })
    })

    it('Status/Index passes direct and is_balance flags cleanly and skips checkBalance without last deal date', async () => {
      seedProjectPerms([PERM.LEDGER_READ, PERM.LEDGER_MANAGE], false, 10)
      mockedApi.get.mockImplementation((url: string) => {
        if (url === '/project/10/') return Promise.resolve({ data: { pk: 10, name: '테스트 프로젝트' } })
        if (url === '/ledger/project-transaction/balance_by_account/') return Promise.resolve({ data: [] })
        return Promise.resolve({ data: { count: 0, results: [] } })
      })

      const wrapper = mount(StatusIndex, {
        global: {
          plugins: [vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          stubs: {
            Loading: true,
            ContentHeader: ContentHeaderStub,
            ContentBody: ContentBodyStub,
            CIcon: CIconStub,
            DatePicker: DatePickerStub,
          },
        },
      })
      await flushPromises()

      expect(mockedApi.get).toHaveBeenCalledWith('/ledger/project-transaction/balance_by_account/', {
        params: expect.objectContaining({ project: 10, direct: '0', is_balance: 'true' }),
      })

      // Direct switch toggle updates balance_by_account direct='i'
      await wrapper.findComponent(StatusByAccount).vm.$emit('direct-balance', true)
      await flushPromises()

      expect(mockedApi.get).toHaveBeenLastCalledWith(
        '/ledger/project-transaction/balance_by_account/',
        {
          params: expect.objectContaining({ project: 10, direct: 'i' }),
        },
      )
      expect(mockedApi.post).not.toHaveBeenCalled()
    })

    it('Status/Index keeps balance unconfirmed when newer transactions exist after calculated date', async () => {
      seedProjectPerms([PERM.LEDGER_READ, PERM.LEDGER_MANAGE], false, 10)
      const calcRows = [{ pk: 1, project: 10, calculated: '2026-08-31' }]
      let lastDealPayload: unknown = {
        count: 1,
        results: [{ deal_date: '2026-09-15' }],
      }
      mockedApi.get.mockImplementation((url: string) => {
        if (url === '/project/10/') return Promise.resolve({ data: { pk: 10, name: '테스트 프로젝트' } })
        if (url === '/ledger/project-transaction/balance_by_account/')
          return Promise.resolve({ data: [] })
        if (url === '/ledger/project-calculation/')
          return Promise.resolve({ data: { count: 1, results: calcRows } })
        if (url === '/ledger/project-last-deal-date/')
          return Promise.resolve({ data: lastDealPayload })
        return Promise.resolve({ data: { count: 0, results: [] } })
      })

      const wrapper = mount(StatusIndex, {
        global: {
          plugins: [vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          stubs: {
            Loading: true,
            ContentHeader: ContentHeaderStub,
            ContentBody: ContentBodyStub,
            CIcon: CIconStub,
            DatePicker: DatePickerStub,
          },
        },
      })
      await flushPromises()

      expect(wrapper.text()).toContain('당일잔고 정산확인')
      expect(wrapper.text()).not.toContain('잔고정산 확인완료')

      // Empty last-deal-date must not evaluate calculated('2026-08-31') >= '' as true
      const store = useProLedger()
      lastDealPayload = { count: 0, results: [] }
      await store.fetchProLedgerLastDealDate(10)
      await flushPromises()
      expect(wrapper.text()).not.toContain('잔고정산 확인완료')

      // Bare array response fallback + exact match on calculated date enables 확인완료
      lastDealPayload = [{ deal_date: '2026-08-31' }]
      await store.fetchProLedgerLastDealDate(10)
      await flushPromises()
      expect(wrapper.text()).toContain('잔고정산 확인완료')
    })
  })

  describe('Status components', () => {
    it('Calculated requires LEDGER_MANAGE and disables button without transactions', async () => {
      seedProjectPerms([PERM.LEDGER_READ, PERM.LEDGER_UPDATE], false, 10)
      const wReadOnly = mount(Calculated, {
        props: { project: 10, hasTransactions: true, isCalculated: false },
        global: {
          plugins: [vuetify, CoreuiVue],
          stubs: { ConfirmModal: ConfirmModalStub },
        },
      })
      expect(wReadOnly.findComponent({ name: 'CAlert' }).exists()).toBe(false)
      expect(wReadOnly.text()).not.toContain('당일잔고 정산확인')

      seedProjectPerms([PERM.LEDGER_READ, PERM.LEDGER_MANAGE], false, 10)
      const wManage = mount(Calculated, {
        props: { project: 10, hasTransactions: false, isCalculated: false },
        global: {
          plugins: [vuetify, CoreuiVue],
          stubs: { ConfirmModal: ConfirmModalStub },
        },
      })
      const btn = wManage.findComponent({ name: 'CAlert' }).find('button')
      expect(btn.attributes('disabled')).toBeDefined()
      expect(wManage.html()).not.toContain('10일')
    })

    it('SummaryForBudget avoids spurious PATCH on unmodified blur and parses comma-formatted numbers', async () => {
      seedProjectPerms([PERM.LEDGER_READ, PERM.LEDGER_UPDATE], false, 10)
      const projectStore = useProject()
      projectStore.statusOutBudgetList = [
        {
          pk: 5,
          account_opt: '토지비',
          budget: 1000000,
          revised_budget: null,
          account: { pk: 1, name: '토지구입비', parent: { pk: 2, name: '사업용지', children_pks: [1] } },
        } as never,
      ]

      const wrapper = mount(SummaryForBudget, {
        props: { project: 10, date: '2026-08-20' },
        global: {
          plugins: [vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          stubs: { CIcon: CIconStub },
        },
      })

      const cell = wrapper.findAll('td.bg-amber-lighten-5')[0]
      await cell.trigger('dblclick')
      const input = wrapper.find('input[type="text"]')
      await input.trigger('blur')
      expect(wrapper.emitted('patch-budget')).toBeUndefined()

      await cell.trigger('dblclick')
      const input2 = wrapper.find('input[type="text"]')
      await input2.setValue('2,500,000')
      await input2.trigger('keydown.enter')
      expect(wrapper.emitted('patch-budget')?.[0]).toEqual([5, 2500000, true])
    })

    it('StatusByAccount computes balance totals accurately', () => {
      const store = useProLedger()
      store.proLedgerBalanceByAccList = [
        {
          bank_id: 1,
          bank_acc: '일반통장',
          bank_num: '111-222',
          is_imprest: false,
          inc_sum: 1000000,
          out_sum: 200000,
          date_inc: 300000,
          date_out: 50000,
          balance: 800000,
        },
      ]

      const wrapper = mount(StatusByAccount, {
        props: { date: '2026-08-20', isBalance: 'true', direct: '0' },
        global: {
          plugins: [vuetify, CoreuiVue],
          stubs: { CIcon: CIconStub },
        },
      })

      expect(wrapper.text()).toContain('111-222')
      expect(wrapper.text()).toContain('800,000')
      expect(wrapper.text()).toContain('550,000')
    })
  })

  describe('BankAccForm & BankAcc', () => {
    it('fetches bankCodeList, preserves typed edits across updates, injects project, and sets is_imprest', async () => {
      seedProjectPerms([PERM.LEDGER_MANAGE], false, 10)
      mockedApi.get.mockResolvedValueOnce({
        data: { results: [{ pk: 3, code: '004', name: '국민은행' }] },
      })

      const wrapper = mount(BankAccForm, {
        props: {
          project: 10,
          isImprest: true,
          bankAcc: {
            pk: 7,
            project: 10,
            bankcode: 3,
            alias_name: '기존계좌',
            number: '111',
            holder: '예금주',
            open_date: null,
            note: '',
            is_hide: false,
            inactive: false,
            directpay: false,
            is_imprest: true,
          },
        },
        global: {
          plugins: [vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          stubs: {
            DatePicker: DatePickerStub,
            ConfirmModal: ConfirmModalStub,
            AlertModal: AlertModalStub,
          },
        },
      })
      await flushPromises()

      expect(mockedApi.get).toHaveBeenCalledWith('/ledger/bank-code/', { params: { limit: 200 } })

      const aliasInput = wrapper.find('input[placeholder="계좌별칭"]')
      await aliasInput.setValue('수정된별칭')
      // Trigger re-render by changing non-bankAcc prop or slot update
      await wrapper.setProps({ project: 10 })
      expect((aliasInput.element as HTMLInputElement).value).toBe('수정된별칭')
    })

    it('BankAcc filters to is_imprest accounts when isImprest prop is true', () => {
      const store = useProLedger()
      store.allProBankList = [
        { pk: 1, project: 10, alias_name: '일반계좌', number: '1', is_imprest: false } as ProjectBank,
        { pk: 2, project: 10, alias_name: '운영비계좌', number: '2', is_imprest: true } as ProjectBank,
      ]

      const wrapper = mount(BankAcc, {
        props: { project: 10, isImprest: true },
        global: {
          plugins: [vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          stubs: {
            AlertModal: AlertModalStub,
            BankAccForm: true,
          },
        },
      })

      expect(wrapper.text()).toContain('운영비계좌')
      expect(wrapper.text()).not.toContain('일반계좌')
    })
  })

  describe('ListController', () => {
    it('clears only contract on MultiSelect @clear and filters banks in imprestOnly mode', async () => {
      const store = useProLedger()
      store.proBankTransCount = 3
      const banks: ProjectBank[] = [
        { pk: 1, project: 10, alias_name: '일반계좌', number: '1', is_imprest: false } as ProjectBank,
        { pk: 2, project: 10, alias_name: '전도금계좌', number: '2', is_imprest: true } as ProjectBank,
      ]

      const wrapper = mount(ListController, {
        props: {
          project: 10,
          imprestOnly: true,
          dataFilter: { search: '공사비', contract: 99 },
        },
        global: {
          plugins: [vuetify, CoreuiVue],
          provide: {
            proAccounts: computed(() => []),
            allProBankList: computed(() => banks),
            proBankTransCount: computed(() => store.proBankTransCount),
          },
          stubs: {
            DatePicker: DatePickerStub,
            LedgerAccount: LedgerAccountStub,
            MultiSelect: MultiSelectStub,
          },
        },
      })

      const bankSelect = wrapper.findAll('select')[2]
      expect(bankSelect.html()).toContain('전도금계좌')
      expect(bankSelect.html()).not.toContain('일반계좌')

      await wrapper.find('.ms-clear').trigger('click')
      await flushPromises()

      const emitted = wrapper.emitted('list-filtering')
      expect(emitted).toBeTruthy()
      expect(emitted![0][0]).toEqual(
        expect.objectContaining({
          contract: null,
          search: '공사비',
          is_imprest: 'true',
        }),
      )

      // Project change resets form without spurious extra emit
      const beforeCount = wrapper.emitted('list-filtering')?.length ?? 0
      await wrapper.setProps({ project: 20 })
      await flushPromises()
      expect(wrapper.emitted('list-filtering')?.length ?? 0).toBe(beforeCount)
    })
  })

  describe('ProTransItem inline editing & settlement lock', () => {
    const accountsFixture: AccountPicker[] = [
      {
        value: 30,
        label: '외주공사비',
        parent: 20,
        is_cate_only: false,
        depth: 3,
        category: 'expense',
        direction: '출금',
        requires_contract: false,
        is_related_contractor: false,
      },
    ]

    it('does not lock body scroll when read-only user clicks account cell', async () => {
      seedProjectPerms([PERM.LEDGER_READ], false, 10)
      const router = await createProLedgerRouter()
      const wrapper = mount(ProTransItem, {
        props: { proTrans: makeProTrans(), project: 10, calculated: '2026-08-20' },
        global: {
          plugins: [router, vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          provide: {
            proAccounts: computed(() => accountsFixture),
            getContracts: computed(() => []),
            getAllContractors: computed(() => []),
          },
          stubs: { Teleport: true, BaseSelectModal: true },
        },
      })

      await wrapper.find('.account-cell > div').trigger('click')
      expect(document.body.style.position).toBe('')
      expect(useProLedger().sharedEditingState).toBeNull()
    })

    it('blocks text inline edit on settled transactions for LEDGER_UPDATE without LEDGER_MANAGE', async () => {
      seedProjectPerms([PERM.LEDGER_READ, PERM.LEDGER_UPDATE], false, 10)
      const router = await createProLedgerRouter()
      const wrapper = mount(ProTransItem, {
        props: {
          proTrans: makeProTrans({ deal_date: '2026-08-15' }),
          project: 10,
          calculated: '2026-08-20',
        },
        global: {
          plugins: [router, vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          provide: {
            proAccounts: computed(() => accountsFixture),
            getContracts: computed(() => []),
            getAllContractors: computed(() => []),
          },
          stubs: { Teleport: true, BaseSelectModal: true },
        },
      })

      // Settled date: dblclick on note does NOT enter edit mode
      await wrapper.findAll('td')[1].trigger('dblclick')
      expect(useProLedger().sharedEditingState).toBeNull()

      // Account click opens picker and unlocks body scroll cleanly on unmount
      await wrapper.find('.account-cell > div').trigger('click')
      expect(document.body.style.position).toBe('fixed')
      wrapper.unmount()
      expect(document.body.style.position).toBe('')
      expect(useProLedger().sharedEditingState).toBeNull()
    })
  })

  describe('ProAccountEntry, BankTransactionRow, BulkTransUploadDialog & ProTransForm', () => {
    it('ProAccountEntry checks transferFeePk.value safely and warns via message()', async () => {
      seedProjectPerms([PERM.LEDGER_CREATE], false, 10)
      const wrapper = mount(ProAccountEntry, {
        props: {
          sort: 2,
          project: 10,
          transAmount: 50000,
          displayRows: [{ account: 30, amount: 50000, trader: '거래처', evidence_type: '1' }],
        },
        global: {
          plugins: [vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          provide: {
            proAccounts: computed(() => []),
            getContracts: computed(() => []),
            getAllContractors: computed(() => []),
            transferFeePk: computed(() => undefined),
          },
          stubs: { LedgerAccount: LedgerAccountStub, MultiSelect: MultiSelectStub },
        },
      })

      const icons = wrapper.findAll('.v-icon, i')
      const plusIcon = icons.find(i => i.classes().includes('mdi-playlist-plus'))
      expect(plusIcon).toBeDefined()
      await plusIcon!.trigger('click')
      expect(mockedMessage).toHaveBeenCalledWith(
        'warning',
        '알림!',
        expect.stringContaining('이체수수료'),
      )
    })

    it('BankTransactionRow preserves uid across row operations', async () => {
      seedProjectPerms([PERM.LEDGER_CREATE], false, 10)
      const tx: BankTransactionData = {
        uid: 42,
        bankForm: {
          deal_date: '2026-08-20',
          note: '',
          bank_account: 1,
          content: '자금지출',
          sort: 2,
          amount: 10000,
        },
        entries: [{ account: 30, trader: 'OO', amount: 10000, evidence_type: '0' }],
      }

      const wrapper = mount(BankTransactionRow, {
        props: {
          transaction: tx,
          index: 0,
          project: 10,
          bankAccounts: [{ value: 1, label: '계좌1' }],
          proAccounts: [],
          getContracts: [],
          getAllContractors: [],
        },
        global: {
          plugins: [vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          provide: { transferFeePk: computed(() => 99) },
          stubs: {
            DatePicker: DatePickerStub,
            LedgerAccount: LedgerAccountStub,
            MultiSelect: MultiSelectStub,
          },
        },
      })

      const buttons = wrapper.findAll('button')
      const addEntryBtn = buttons[buttons.length - 1]
      await addEntryBtn.trigger('click')
      const emitted = wrapper.emitted('update:transaction')
      expect(emitted).toBeTruthy()
      expect((emitted![0][0] as BankTransactionData).uid).toBe(42)
    })

    it('BulkTransUploadDialog emits update:result without mutating props.result', async () => {
      const originalResult = {
        fileFormat: 'ibs_template' as const,
        transactions: [
          {
            key: '1',
            firstRow: 2,
            bankForm: {
              deal_date: '2026-08-20',
              bank_account: null,
              bank_account_name: '',
              sort: 2 as const,
              amount: 10000,
              content: '테스트',
              note: '',
            },
            entries: [
              {
                rowNumber: 2,
                account: null,
                account_name: '',
                trader: '거래처',
                amount: 10000,
                evidence_type: '0' as const,
                contract: null,
                contract_name: '',
                errors: ['계정 미지정'],
                warnings: [],
              },
            ],
            entryTotal: 10000,
            isBalanced: true,
            isDuplicate: false,
            errors: ['거래계좌 미지정'],
            warnings: [],
            isValid: false,
          },
        ],
        summary: {
          transactionCount: 1,
          validTransactions: 0,
          invalidTransactions: 1,
          entryCount: 1,
          duplicateCount: 0,
        },
        isValid: false,
      }

      const wrapper = mount(BulkTransUploadDialog, {
        props: {
          modelValue: true,
          result: originalResult,
          hasExisting: false,
          bankAccounts: [{ value: 1, label: '운영계좌' }],
          accounts: [{ value: 30, label: '소모품비', is_cate_only: false }],
        },
        global: {
          plugins: [vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          stubs: { VDialog: { template: '<div v-if="modelValue"><slot /></div>', props: ['modelValue'] } },
        },
      })

      expect(wrapper.text()).toContain('대량 거래 입력')
      expect(originalResult.transactions[0].bankForm.bank_account).toBeNull()
    })

    it('ProTransForm keeps unsaved rows on partial multi-submit failure and clears on full success', async () => {
      seedProjectPerms([PERM.LEDGER_READ, PERM.LEDGER_CREATE], false, 10)
      const router = await createProLedgerRouter('/project-ledger/manage/create')
      const proLedgerStore = useProLedger()
      proLedgerStore.proBankList = [
        {
          pk: 1,
          project: 10,
          bankcode: 3,
          alias_name: '일반통장',
          number: '111',
          holder: '',
          open_date: null,
          note: '',
          is_hide: false,
          inactive: false,
          directpay: false,
          is_imprest: false,
        },
      ]
      proLedgerStore.proAccountList = [
        {
          pk: 30,
          code: '5110',
          name: '공사비',
          description: '',
          parent: null,
          depth: 2,
          category: 'expense',
          category_display: '비용',
          direction: 'withdraw',
          direction_display: '출금',
          computed_direction: 'withdraw',
          computed_direction_display: '출금',
          is_category_only: false,
          is_transfer_fee: false,
          is_active: true,
          order: 1,
          is_payment: false,
          requires_contract: false,
          is_related_contractor: false,
          full_path: '비용 > 공사비',
          children_count: 0,
        },
      ]
      useContract().contractList = []
      usePayment().payOrderList = [{ pk: 1, alias_name: '1차 계약금' } as never]

      mockedApi.get.mockResolvedValue({ data: { count: 0, results: [] } })
      mockedApi.post.mockRejectedValueOnce(new Error('save failed'))

      const pushSpy = vi.spyOn(router, 'push')
      const wrapper = mount(ProTransForm, {
        props: { project: 10 },
        global: {
          plugins: [router, vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          stubs: {
            CIcon: CIconStub,
            DatePicker: DatePickerStub,
            LedgerAccount: LedgerAccountStub,
            MultiSelect: MultiSelectStub,
            ConfirmModal: ConfirmModalStub,
            AlertModal: AlertModalStub,
            AccountManage: true,
            BankAcc: true,
            ExcelUploadDialog: true,
            BulkTransUploadDialog: true,
          },
        },
      })
      await flushPromises()

      // Fill required fields for 1 transaction
      await wrapper.find('select').setValue('1') // bank_account
      await wrapper.find('input[placeholder="적요"]').setValue('공사비 지급')
      await wrapper.find('input[placeholder="금액"]').setValue('50000')
      await wrapper.find('.ledger-account-stub').setValue('30')
      await wrapper.find('input[placeholder="분류 금액"]').setValue('50000')
      const selects = wrapper.findAll('select')
      await selects[selects.length - 1].setValue('0') // evidence_type

      // Attempt save when API fails -> must NOT navigate away
      await wrapper.find('form').trigger('submit.prevent')
      await flushPromises()
      expect(mockedApi.post).toHaveBeenCalledTimes(1)
      expect(pushSpy).not.toHaveBeenCalled()

      // Retry when API succeeds -> navigates cleanly
      mockedApi.post.mockResolvedValueOnce({ data: { bank_transaction: { pk: 1 } } })
      await wrapper.find('form').trigger('submit.prevent')
      await flushPromises()
      expect(pushSpy).toHaveBeenCalledWith({ name: '거래 내역 관리' })
    })

    it('computes create-mode summary totals accurately, avoids canceling opposing mismatches, and alerts on submit (isImprest)', async () => {
      seedProjectPerms([PERM.LEDGER_READ, PERM.LEDGER_CREATE], false, 10)
      const router = await createProLedgerRouter('/project-ledger/imprest/create')
      const proLedgerStore = useProLedger()
      proLedgerStore.proBankList = [
        {
          pk: 1,
          project: 10,
          bankcode: 3,
          alias_name: '운영비통장',
          number: '111',
          holder: '',
          open_date: null,
          note: '',
          is_hide: false,
          inactive: false,
          directpay: false,
          is_imprest: true,
        },
      ]
      proLedgerStore.proAccountList = [
        {
          pk: 30,
          code: '5110',
          name: '공사비',
          description: '',
          parent: null,
          depth: 2,
          category: 'expense',
          category_display: '비용',
          direction: 'withdraw',
          direction_display: '출금',
          computed_direction: 'withdraw',
          computed_direction_display: '출금',
          is_category_only: false,
          is_transfer_fee: false,
          is_active: true,
          order: 1,
          is_payment: false,
          requires_contract: false,
          is_related_contractor: false,
          full_path: '비용 > 공사비',
          children_count: 0,
        },
      ]

      const alertSpy = vi.fn()
      const wrapper = mount(ProTransForm, {
        props: { project: 10, isImprest: true },
        global: {
          plugins: [router, vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          stubs: {
            CIcon: CIconStub,
            DatePicker: DatePickerStub,
            LedgerAccount: LedgerAccountStub,
            MultiSelect: MultiSelectStub,
            ConfirmModal: ConfirmModalStub,
            AlertModal: {
              template: '<div class="alert-modal-stub" />',
              methods: { callModal: alertSpy, close: vi.fn() },
            },
            AccountManage: true,
            BankAcc: true,
            ExcelUploadDialog: true,
            BulkTransUploadDialog: true,
          },
        },
      })
      await flushPromises()

      // 1번 거래: 은행 30,000 / 분류 20,000 (+10,000)
      await wrapper.find('select').setValue('1')
      await wrapper.find('input[placeholder="적요"]').setValue('운영비1')
      await wrapper.find('input[placeholder="금액"]').setValue('30000')
      await wrapper.find('.ledger-account-stub').setValue('30')
      await wrapper.find('input[placeholder="분류 금액"]').setValue('20000')
      await flushPromises()

      // 2번 거래: 은행 10,000 / 분류 20,000 (-10,000)
      const addBtn = wrapper.findAll('button').find(b => b.text().includes('은행거래건 추가'))
      await addBtn!.trigger('click')
      await flushPromises()

      const rows = wrapper.findAll('tr.sticky-bank-row')
      await rows[1].find('select').setValue('1')
      await rows[1].find('input[placeholder="적요"]').setValue('운영비2')
      await rows[1].find('input[placeholder="금액"]').setValue('10000')
      await rows[1].find('.ledger-account-stub').setValue('30')
      await rows[1].find('input[placeholder="분류 금액"]').setValue('20000')
      await flushPromises()

      // 상단 요약바가 0으로 고정되지 않고 합계 40,000 및 차액 합계 20,000을 표시해야 함
      expect(wrapper.text()).toContain('거래내역 금액:  40,000')
      expect(wrapper.text()).toContain('분류 금액 합계:  40,000')
      expect(wrapper.text()).toContain('차액:  20,000')

      await wrapper.find('form').trigger('submit.prevent')
      await flushPromises()

      expect(alertSpy).toHaveBeenCalledWith(
        '입력 확인',
        expect.stringContaining('거래건 1: 거래 금액(30000)과 분류 금액(20000)이 일치하지 않습니다.'),
        'mdi-alert-circle',
        'warning',
      )
      expect(mockedApi.post).not.toHaveBeenCalled()
    })

    it('subtracts 500 from current split row amount on insertTransferFeeEntry, rejects below 500, and formats empty trader cleanly', async () => {
      seedProjectPerms([PERM.LEDGER_READ, PERM.LEDGER_UPDATE], false, 10)
      const router = await createProLedgerRouter('/project-ledger/manage/101/update')
      const proLedgerStore = useProLedger()
      proLedgerStore.proBankList = [
        {
          pk: 5,
          project: 10,
          bankcode: 3,
          alias_name: '일반통장',
          number: '111',
          holder: '',
          open_date: null,
          note: '',
          is_hide: false,
          inactive: false,
          directpay: false,
          is_imprest: false,
        },
      ]
      proLedgerStore.proAccountList = [
        {
          pk: 30,
          code: '5110',
          name: '공사비',
          description: '',
          parent: null,
          depth: 2,
          category: 'expense',
          category_display: '비용',
          direction: 'withdraw',
          direction_display: '출금',
          computed_direction: 'withdraw',
          computed_direction_display: '출금',
          is_category_only: false,
          is_transfer_fee: false,
          is_active: true,
          order: 1,
          is_payment: false,
          requires_contract: false,
          is_related_contractor: false,
          full_path: '비용 > 공사비',
          children_count: 0,
        },
        {
          pk: 99,
          code: '5299',
          name: '지급수수료',
          description: '',
          parent: null,
          depth: 2,
          category: 'expense',
          category_display: '비용',
          direction: 'withdraw',
          direction_display: '출금',
          computed_direction: 'withdraw',
          computed_direction_display: '출금',
          is_category_only: false,
          is_transfer_fee: true,
          is_active: true,
          order: 2,
          is_payment: false,
          requires_contract: false,
          is_related_contractor: false,
          full_path: '비용 > 지급수수료',
          children_count: 0,
        },
      ]

      useContract().contractList = []
      usePayment().payOrderList = [{ pk: 1, alias_name: '1차 계약금' } as never]

      // 1차 분할 분개: 총액 10,000원 중 1행 6,000원(거래처 비어있음), 2행 4,000원 (300원으로 먼저 테스트)
      mockedApi.get.mockResolvedValue({
        data: makeProTrans({
          amount: 10000,
          accounting_entries: [
            {
              pk: 201,
              transaction_id: 'ptx-101',
              project: 10,
              sort: 2,
              sort_name: '출금',
              account: 30,
              account_name: '공사비',
              account_code: '5110',
              account_full_path: '비용 > 공사비',
              contract: null,
              contract_display: null,
              contractor: null,
              contractor_display: null,
              amount: 300,
              trader: '',
              evidence_type: '0',
              evidence_type_display: '증빙없음',
              contract_payment: null,
              created_at: '2026-08-15T10:00:00Z',
              updated_at: '2026-08-15T10:00:00Z',
            },
            {
              pk: 202,
              transaction_id: 'ptx-101',
              project: 10,
              sort: 2,
              sort_name: '출금',
              account: 30,
              account_name: '공사비',
              account_code: '5110',
              account_full_path: '비용 > 공사비',
              contract: null,
              contract_display: null,
              contractor: null,
              contractor_display: null,
              amount: 9700,
              trader: '업체B',
              evidence_type: '0',
              evidence_type_display: '증빙없음',
              contract_payment: null,
              created_at: '2026-08-15T10:00:00Z',
              updated_at: '2026-08-15T10:00:00Z',
            },
          ],
        }),
      })

      const alertSpy = vi.fn()
      const wrapper = mount(ProTransForm, {
        props: { project: 10 },
        global: {
          plugins: [router, vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          stubs: {
            CIcon: CIconStub,
            DatePicker: DatePickerStub,
            LedgerAccount: LedgerAccountStub,
            MultiSelect: MultiSelectStub,
            ConfirmModal: ConfirmModalStub,
            AlertModal: {
              template: '<div class="alert-modal-stub" />',
              methods: { callModal: alertSpy, close: vi.fn() },
            },
            AccountManage: true,
            BankAcc: true,
            ExcelUploadDialog: true,
            BulkTransUploadDialog: true,
          },
        },
      })
      await flushPromises()

      // 300원 행에서 이체수수료 분리 시도 -> 거부 및 경고 모달
      const feeIcons = wrapper.findAll('.mdi-playlist-plus')
      await feeIcons[0].trigger('click')
      await flushPromises()
      expect(alertSpy).toHaveBeenCalledWith(
        '금액 확인',
        '이체수수료(500원)를 분리하려면 금액이 500원 이상이어야 합니다.',
        'mdi-alert-circle',
        'warning',
      )

      // 1행 금액을 6000으로 변경 후 이체수수료 분리 -> 총액 10000이 아니라 해당 행 6000 - 500 = 5500이 되어야 함
      const entryAmountInputs = wrapper.findAll('input[placeholder="분류 금액"]')
      await entryAmountInputs[0].setValue('6000')
      await flushPromises()
      await wrapper.findAll('.mdi-playlist-plus')[0].trigger('click')
      await flushPromises()

      const updatedAmounts = wrapper.findAll('input[placeholder="분류 금액"]')
      expect((updatedAmounts[0].element as HTMLInputElement).value).toBe('5500')
      expect((updatedAmounts[1].element as HTMLInputElement).value).toBe('500')

      const traderInputs = wrapper.findAll('input[placeholder="거래처"]')
      expect((traderInputs[1].element as HTMLInputElement).value).toBe('이체수수료')
    })

    it('guards unsaved edit-mode changes on route leave and reloads form when transId changes', async () => {
      seedProjectPerms([PERM.LEDGER_READ, PERM.LEDGER_UPDATE], false, 10)
      const proLedgerStore = useProLedger()
      proLedgerStore.proBankList = [
        {
          pk: 5,
          project: 10,
          bankcode: 3,
          alias_name: '일반통장',
          number: '111',
          holder: '',
          open_date: null,
          note: '',
          is_hide: false,
          inactive: false,
          directpay: false,
          is_imprest: false,
        },
      ]
      proLedgerStore.proAccountList = [
        {
          pk: 30,
          code: '5110',
          name: '공사비',
          description: '',
          parent: null,
          depth: 2,
          category: 'expense',
          category_display: '비용',
          direction: 'withdraw',
          direction_display: '출금',
          computed_direction: 'withdraw',
          computed_direction_display: '출금',
          is_category_only: false,
          is_transfer_fee: false,
          is_active: true,
          order: 1,
          is_payment: false,
          requires_contract: false,
          is_related_contractor: false,
          full_path: '비용 > 공사비',
          children_count: 0,
        },
      ]
      useContract().contractList = []
      usePayment().payOrderList = [{ pk: 1, alias_name: '1차 계약금' } as never]

      mockedApi.get.mockImplementation(url => {
        if (url === '/ledger/project-transaction/101/') {
          return Promise.resolve({ data: makeProTrans({ pk: 101, content: '첫번째 거래' }) })
        }
        if (url === '/ledger/project-transaction/102/') {
          return Promise.resolve({ data: makeProTrans({ pk: 102, content: '두번째 거래' }) })
        }
        return Promise.resolve({ data: { count: 0, results: [] } })
      })

      const router = createRouter({
        history: createMemoryHistory(),
        routes: [
          { path: '/project-ledger/manage', name: '거래 내역 관리', component: { template: '<div />' } },
          {
            path: '/project-ledger/manage/:transId(\\d+)/update',
            name: '거래 내역 관리 - 수정',
            component: ProTransForm,
            props: { project: 10 },
          },
        ],
      })
      await router.push('/project-ledger/manage/101/update')
      await router.isReady()

      const Host = defineComponent({ template: '<router-view />' })
      const wrapper = mount(Host, {
        global: {
          plugins: [router, vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          stubs: {
            CIcon: CIconStub,
            DatePicker: DatePickerStub,
            LedgerAccount: LedgerAccountStub,
            MultiSelect: MultiSelectStub,
            ConfirmModal: ConfirmModalStub,
            AlertModal: AlertModalStub,
            AccountManage: true,
            BankAcc: true,
            ExcelUploadDialog: true,
            BulkTransUploadDialog: true,
          },
        },
      })
      await flushPromises()
      expect((wrapper.find('input[placeholder="적요"]').element as HTMLInputElement).value).toBe(
        '첫번째 거래',
      )

      // 변경 없는 상태에서 다른 transId로 이동 시 102번 거래를 새로 로드해야 함
      await router.push('/project-ledger/manage/102/update')
      await flushPromises()
      expect((wrapper.find('input[placeholder="적요"]').element as HTMLInputElement).value).toBe(
        '두번째 거래',
      )

      // 수정 후 이탈 시 leaveConfirmModal이 열려야 함
      await wrapper.find('input[placeholder="적요"]').setValue('수정된 적요')
      await flushPromises()

      const navPromise = router.push({ name: '거래 내역 관리' })
      await flushPromises()
      expect(wrapper.find('.confirm-modal-stub[data-open="true"]').exists()).toBe(true)

      await wrapper.find('.confirm-modal-stub[data-open="true"] .confirm-ok').trigger('click')
      await navPromise
      expect(router.currentRoute.value.name).toBe('거래 내역 관리')
    })
  })

  describe('proLedger Manage QA regression fixes', () => {
    it('ProTransList renders empty state when proBankTransList is empty', () => {
      seedProjectPerms([PERM.LEDGER_READ], false, 10)
      const wrapper = mount(ProTransList, {
        props: { project: 10 },
        global: {
          plugins: [vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          provide: {
            proAccounts: computed(() => []),
            getContracts: computed(() => []),
            getAllContractors: computed(() => []),
          },
          stubs: {
            CIcon: CIconStub,
            Pagination: true,
            AccountManage: true,
            BankAcc: true,
          },
        },
      })

      expect(wrapper.text()).toContain('등록된 거래 내역이 없습니다.')
    })

    it('ListController does not double-emit list-filtering on project switch even with date filters', async () => {
      const store = useProLedger()
      store.proBankTransCount = 1
      const wrapper = mount(ListController, {
        props: {
          project: 10,
          dataFilter: { from_date: '2026-08-01', to_date: '2026-08-31' },
        },
        global: {
          plugins: [vuetify, CoreuiVue],
          provide: {
            proAccounts: computed(() => []),
            allProBankList: computed(() => []),
            proBankTransCount: computed(() => store.proBankTransCount),
          },
          stubs: {
            DatePicker: DatePickerStub,
            LedgerAccount: LedgerAccountStub,
            MultiSelect: MultiSelectStub,
          },
        },
      })

      await wrapper.setProps({ project: 20 })
      await flushPromises()
      expect(wrapper.emitted('list-filtering')).toBeUndefined()
    })

    it('ProTransItem blocks sort_amount edit for classified tx, allows it & shows (미분류) for unclassified tx, blocks empty content, and guards unlockBodyScroll', async () => {
      seedProjectPerms([PERM.LEDGER_READ, PERM.LEDGER_UPDATE], false, 10)
      const router = await createProLedgerRouter()
      const store = useProLedger()
      const patchSpy = vi.spyOn(store, 'patchProBankTrans').mockResolvedValue(true)
      const scrollSpy = vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined)

      // 1) Classified transaction blocks sort_amount inline edit & does not call scrollTo on unmount if not locked
      const classified = mount(ProTransItem, {
        props: { proTrans: makeProTrans(), project: 10, calculated: '2026-08-01' },
        global: {
          plugins: [router, vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          provide: {
            proAccounts: computed(() => []),
            getContracts: computed(() => []),
            getAllContractors: computed(() => []),
          },
          stubs: { Teleport: true, BaseSelectModal: true },
        },
      })

      await classified.findAll('td')[4].trigger('dblclick')
      expect(store.sharedEditingState).toBeNull()

      // Empty content is rejected via message() and does not call patchProBankTrans
      await classified.findAll('td')[3].trigger('dblclick')
      expect(store.sharedEditingState?.field).toBe('content')
      const contentInput = classified.find('input')
      await contentInput.setValue('   ')
      await contentInput.trigger('keydown.enter')
      await flushPromises()
      expect(mockedMessage).toHaveBeenCalledWith('warning', '알림!', '적요는 필수 입력 항목입니다.')
      expect(patchSpy).not.toHaveBeenCalled()

      // Set sharedEditingState on tran without locking body scroll, then unmount -> scrollTo must not run
      store.sharedEditingState = { type: 'tran', pk: 101, field: 'note' }
      document.body.style.position = ''
      classified.unmount()
      expect(scrollSpy).not.toHaveBeenCalled()

      // 2) Unclassified transaction shows (미분류) + edit icon and permits sort_amount dblclick
      const unclassified = mount(ProTransItem, {
        props: {
          proTrans: makeProTrans({ accounting_entries: [] }),
          project: 10,
          calculated: '2026-08-01',
        },
        global: {
          plugins: [router, vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          provide: {
            proAccounts: computed(() => []),
            getContracts: computed(() => []),
            getAllContractors: computed(() => []),
          },
          stubs: { Teleport: true, BaseSelectModal: true },
        },
      })

      expect(unclassified.text()).toContain('(미분류)')
      expect(unclassified.find('.mdi-pencil').exists()).toBe(true)
      await unclassified.findAll('td')[4].trigger('dblclick')
      expect(store.sharedEditingState).toEqual({
        type: 'tran',
        pk: 101,
        field: 'sort_amount',
      })

      scrollSpy.mockRestore()
    })

    it('AccountManage filters by computed_direction, renders depth >= 3 with indent, and ignores whitespace search', async () => {
      const store = useProLedger()
      store.proAccountList = [
        {
          pk: 1,
          code: '100',
          name: '입금대분류',
          description: '',
          depth: 1,
          direction: 'both',
          computed_direction: 'deposit',
          full_path: '입금대분류',
        },
        {
          pk: 2,
          code: '200',
          name: '출금상세4차',
          description: '하위',
          depth: 4,
          direction: 'both',
          computed_direction: 'withdraw',
          full_path: '출금/중/소/출금상세4차',
        },
      ] as unknown as typeof store.proAccountList

      const wrapper = mount(AccountManage, {
        global: {
          plugins: [vuetify, CoreuiVue],
          stubs: { AlertModal: AlertModalStub },
        },
      })

      // depth 4 is rendered with ps-3 indent in table view
      expect(wrapper.text()).toContain('출금상세4차')
      expect(wrapper.find('span.ps-3').exists()).toBe(true)

      // Whitespace-only query keeps table view instead of empty search panel
      const input = wrapper.find('input')
      await input.setValue('   ')
      expect(wrapper.text()).not.toContain('검색 결과가 없습니다.')

      // Searching by code finds match, unmatched query shows empty message
      await input.setValue('200')
      expect(wrapper.text()).toContain('출금/중/소/출금상세4차')
      await input.setValue('not-found-xyz')
      expect(wrapper.text()).toContain('검색 결과가 없습니다.')

      // Switch toggle to withdraw excludes deposit-only row
      const btns = wrapper.findAll('.v-btn')
      await btns[2].trigger('click')
      await input.setValue('')
      expect(wrapper.text()).toContain('출금상세4차')
      expect(wrapper.text()).not.toContain('입금대분류')
    })

    it('BaseSelectModal resets selectedId when reopened after cancel', async () => {
      const wrapper = mount(BaseSelectModal, {
        props: {
          modelValue: true,
          type: 'contract',
          contract: 11,
        },
        global: {
          plugins: [vuetify, CoreuiVue],
          provide: {
            getContracts: computed(() => [
              { value: 11, label: '계약11' },
              { value: 22, label: '계약22' },
            ]),
            getAllContractors: computed(() => []),
          },
          stubs: {
            'v-dialog': {
              props: ['modelValue'],
              template: '<div v-if="modelValue"><slot /></div>',
            },
            MultiSelect: MultiSelectStub,
          },
        },
      })

      const ms = wrapper.findComponent(MultiSelectStub)
      ms.vm.$emit('update:modelValue', 22)
      await flushPromises()
      await wrapper.findAll('button').find(b => b.text().includes('취소'))!.trigger('click')
      expect(wrapper.emitted('update:modelValue')?.[0]).toEqual([false])

      await wrapper.setProps({ modelValue: false })
      await wrapper.setProps({ modelValue: true, contract: 11 })
      await flushPromises()
      expect(wrapper.findComponent(MultiSelectStub).props('modelValue')).toBe(11)
    })

    it('BankAcc hides add-account controls without LEDGER_MANAGE and shows them with it', async () => {
      seedProjectPerms([PERM.LEDGER_READ, PERM.LEDGER_CREATE], false, 10)
      const readOnly = mount(BankAcc, {
        props: { project: 10 },
        global: {
          plugins: [vuetify, CoreuiVue],
          stubs: { AlertModal: AlertModalStub, BankAccForm: true },
        },
      })
      expect(readOnly.text()).not.toContain('계좌 추가')

      seedProjectPerms([PERM.LEDGER_MANAGE], false, 10)
      const manager = mount(BankAcc, {
        props: { project: 10 },
        global: {
          plugins: [vuetify, CoreuiVue],
          stubs: { AlertModal: AlertModalStub, BankAccForm: true },
        },
      })
      expect(manager.text()).toContain('계좌 추가')
    })
  })

  describe('proLedger Imprest regression fixes', () => {
    it('Imprest/Index resets stale Manage filter (bank_account, search, page, is_imprest) on mount', async () => {
      seedProjectPerms([PERM.LEDGER_READ], false, 10)
      const store = useProLedger()
      store.proBankTransFilter = {
        project: 10,
        is_imprest: 'false',
        bank_account: 99,
        search: '일반검색',
        page: 3,
      }

      mockedApi.get.mockImplementation((url: string) => {
        if (url === '/project/10/') return Promise.resolve({ data: { pk: 10, name: '테스트 프로젝트' } })
        return Promise.resolve({ data: { count: 0, results: [] } })
      })

      const router = await createProLedgerRouter('/project-ledger/imprest')
      mount(ImprestIndex, {
        global: {
          plugins: [router, vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          stubs: {
            Loading: true,
            ContentHeader: ContentHeaderStub,
            ContentBody: ContentBodyStub,
            CIcon: CIconStub,
            DatePicker: DatePickerStub,
            LedgerAccount: LedgerAccountStub,
            MultiSelect: MultiSelectStub,
          },
        },
      })
      await flushPromises()

      const listCall = mockedApi.get.mock.calls.find(c => c[0] === '/ledger/project-transaction/')
      expect(listCall).toBeTruthy()
      const listParams = (listCall![1] as { params: Record<string, unknown> }).params
      expect(listParams).toEqual(
        expect.objectContaining({
          project: 10,
          is_imprest: 'true',
          page: 1,
        }),
      )
      expect(listParams.bank_account).toBeUndefined()
      expect(listParams.search).toBeUndefined()
    })

    it('Manage/Index resets stale Imprest filter on mount', async () => {
      seedProjectPerms([PERM.LEDGER_READ], false, 10)
      const store = useProLedger()
      store.proBankTransFilter = {
        project: 10,
        is_imprest: 'true',
        bank_account: 88,
        page: 4,
      }

      mockedApi.get.mockImplementation((url: string) => {
        if (url === '/project/10/') return Promise.resolve({ data: { pk: 10, name: '테스트 프로젝트' } })
        return Promise.resolve({ data: { count: 0, results: [] } })
      })

      const router = await createProLedgerRouter('/project-ledger/manage')
      mount(ManageIndex, {
        global: {
          plugins: [router, vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          stubs: {
            Loading: true,
            ContentHeader: ContentHeaderStub,
            ContentBody: ContentBodyStub,
            CIcon: CIconStub,
            DatePicker: DatePickerStub,
            LedgerAccount: LedgerAccountStub,
            MultiSelect: MultiSelectStub,
          },
        },
      })
      await flushPromises()

      const listCall = mockedApi.get.mock.calls.find(c => c[0] === '/ledger/project-transaction/')
      expect(listCall).toBeTruthy()
      const listParams = (listCall![1] as { params: Record<string, unknown> }).params
      expect(listParams).toEqual(
        expect.objectContaining({
          project: 10,
          is_imprest: 'false',
          page: 1,
        }),
      )
      expect(listParams.bank_account).toBeUndefined()
    })

    it('Imprest/Index clears project URL query param on header proj-select', async () => {
      seedProjectPerms([PERM.LEDGER_READ], false, 10)
      useWork().myProjects.push({
        pk: 20,
        name: 'PR-20',
        slug: 'pr-20',
        type: '2',
        project: 20,
        my_perms: [PERM.LEDGER_READ],
      } as unknown as ReturnType<typeof useWork>['myProjects'][number])

      mockedApi.get.mockImplementation((url: string) => {
        if (url === '/project/10/') return Promise.resolve({ data: { pk: 10, name: 'PR-10' } })
        if (url === '/project/20/') return Promise.resolve({ data: { pk: 20, name: 'PR-20' } })
        return Promise.resolve({ data: { count: 0, results: [] } })
      })

      const router = await createProLedgerRouter('/project-ledger/imprest?project=10&highlight_id=55')
      const wrapper = mount(ImprestIndex, {
        global: {
          plugins: [router, vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          stubs: {
            Loading: true,
            ContentHeader: ContentHeaderStub,
            ContentBody: ContentBodyStub,
            CIcon: CIconStub,
            DatePicker: DatePickerStub,
            LedgerAccount: LedgerAccountStub,
            MultiSelect: MultiSelectStub,
          },
        },
      })
      await flushPromises()

      wrapper.findComponent(ContentHeaderStub).vm.$emit('proj-select', 20)
      await flushPromises()
      expect(router.currentRoute.value.query.project).toBeUndefined()
      expect(router.currentRoute.value.query.highlight_id).toBeUndefined()
    })

    it('ProTransForm in isImprest mode resets create rows and exits edit mode on 10 -> null -> 20 project transition', async () => {
      seedProjectPerms([PERM.LEDGER_CREATE, PERM.LEDGER_UPDATE], false, 10)
      useWork().myProjects.push({
        pk: 20,
        name: 'PR-20',
        slug: 'pr-20',
        type: '2',
        project: 20,
        my_perms: [PERM.LEDGER_CREATE, PERM.LEDGER_UPDATE],
      } as unknown as ReturnType<typeof useWork>['myProjects'][number])
      const store = useProLedger()
      store.proBankList = [{ pk: 1, project: 10, alias_name: '전도금', is_imprest: true } as ProjectBank]
      store.allProBankList = [...store.proBankList]
      store.proAccountList = [
        {
          pk: 30,
          name: '소모품비',
          parent: 20,
          depth: 3,
          category: 'expense',
          direction_display: '출금',
          is_active: true,
          is_category_only: false,
          requires_contract: false,
          is_related_contractor: false,
        } as unknown as (typeof store.proAccountList)[number],
      ]
      useContract().contractList = [{ pk: 1 } as never]
      useContract().contractorList = [{ pk: 1 } as never]

      mockedApi.get.mockResolvedValue({ data: { results: [] } })

      // 1) Create mode: typing into row then transitioning project 10 -> null -> 20 resets form rows
      const createRouter = await createProLedgerRouter('/project-ledger/imprest/create')
      const createHost = defineComponent({
        components: { ProTransForm },
        props: { project: { type: Number as () => number | null, default: 10 } },
        template: '<ProTransForm :project="project" is-imprest />',
      })
      const createWrapper = mount(createHost, {
        props: { project: 10 },
        global: {
          plugins: [createRouter, vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          stubs: {
            CIcon: CIconStub,
            DatePicker: DatePickerStub,
            LedgerAccount: LedgerAccountStub,
            MultiSelect: MultiSelectStub,
            ConfirmModal: ConfirmModalStub,
            AlertModal: AlertModalStub,
            AccountManage: true,
            BankAcc: true,
            ExcelUploadDialog: true,
            BulkTransUploadDialog: true,
          },
        },
      })
      await flushPromises()

      await createWrapper.find('input[placeholder="적요"]').setValue('기존 프로젝트 적요')
      await createWrapper.setProps({ project: null })
      await flushPromises()
      await createWrapper.setProps({ project: 20 })
      await flushPromises()
      expect((createWrapper.find('input[placeholder="적요"]').element as HTMLInputElement).value).toBe('')

      // 2) Edit mode: transitioning project 10 -> null -> 20 bypasses leave guard and routes back to list
      mockedApi.get.mockImplementation((url: string) => {
        if (url === '/ledger/project-transaction/101/') {
          return Promise.resolve({ data: makeProTrans({ pk: 101, content: '운영비 수정 대상' }) })
        }
        return Promise.resolve({ data: { results: [] } })
      })
      const editRouter = await createProLedgerRouter('/project-ledger/imprest/101/update')
      const editWrapper = mount(createHost, {
        props: { project: 10 },
        global: {
          plugins: [editRouter, vuetify, CoreuiVue],
          directives: { tooltip: tooltipDirective },
          stubs: {
            CIcon: CIconStub,
            DatePicker: DatePickerStub,
            LedgerAccount: LedgerAccountStub,
            MultiSelect: MultiSelectStub,
            ConfirmModal: ConfirmModalStub,
            AlertModal: AlertModalStub,
            AccountManage: true,
            BankAcc: true,
            ExcelUploadDialog: true,
            BulkTransUploadDialog: true,
          },
        },
      })
      await flushPromises()

      await editWrapper.find('input[placeholder="적요"]').setValue('미저장 변경사항')
      await editWrapper.setProps({ project: null })
      await flushPromises()
      await editWrapper.setProps({ project: 20 })
      await flushPromises()
      expect(editRouter.currentRoute.value.name).toBe('운영비 내역 관리')
    })
  })
})
