<script lang="ts" setup>
import { computed, nextTick, onBeforeMount, provide, ref, watch } from 'vue'
import {
  onBeforeRouteLeave,
  type RouteLocationNormalizedLoaded as Loaded,
  useRoute,
  useRouter,
} from 'vue-router'
import { navMenu, pageTitle } from '@/views/comLedger/_menu/headermixin'
import { useCompany } from '@/store/pinia/company'
import { message } from '@/utils/helper.ts'
import type { Company } from '@/store/types/settings.ts'
import { type DataFilter as Filter, useComLedger } from '@/store/pinia/comLedger'
import { usePerms } from '@/composables/usePerms'
import Loading from '@/components/Loading/Index.vue'
import ContentHeader from '@/layouts/ContentHeader/Index.vue'
import ContentBody from '@/layouts/ContentBody/Index.vue'
import ComLedgerAuthGuard from '@/components/AuthGuard/ComLedgerAuthGuard.vue'
import ListController from './components/ListController.vue'
import AddTransaction from './components/AddTransaction.vue'
import TableTitleRow from '@/components/TableTitleRow.vue'
import TransactionList from './components/TransactionList.vue'
import TransForm from './components/TransForm.vue'

const { canGlobal, PERM } = usePerms()
const canComLedgerCreate = computed(
  () => canGlobal(PERM.HQ_LEDGER_CREATE) || canGlobal(PERM.HQ_LEDGER_MANAGE),
)

const listControl = ref()
const [route, router] = [useRoute() as Loaded & { name: string }, useRouter()]

const highlightId = computed(() => {
  const id = route.query.highlight_id
  if (!id) return null
  const parsed = parseInt(String(id), 10)
  return Number.isNaN(parsed) ? null : parsed
})

// URL에서 company 파라미터 읽기
const urlCompanyId = computed(() => {
  const id = route.query.company
  if (!id) return null
  const parsed = parseInt(String(id), 10)
  return Number.isNaN(parsed) ? null : parsed
})

const PAGE_SIZE = 15 // Django 목록 페이지 크기와 동일하게 유지

const excelUrl = computed(() => {
  const f = dataFilter.value
  const params = new URLSearchParams({
    company: String(company.value ?? ''),
    from_deal_date: f.from_date || '',
    to_deal_date: f.to_date || '',
    sort: String(f.sort || ''),
    account_category: f.account_category || '',
    account: String(f.account || ''),
    affiliate: String(f.affiliate || ''),
    bank_account: String(f.bank_account || ''),
    search: f.search || '',
  })
  return `/excel/com-trans/?${params.toString()}`
})

const comStore = useCompany()
const company = computed(() => (comStore.company as Company)?.pk)

const fetchCompany = async (pk: number) => await comStore.fetchCompany(pk)
const fetchAllDepartList = (com: number) => comStore.fetchAllDepartList(com)

const ledgerStore = useComLedger()
const affiliates = computed(() => ledgerStore.affiliates)
const comAccounts = computed(() => ledgerStore.comAccounts)
const transferFeePk = computed(() => ledgerStore.transferFeePk)
const allComBankList = computed(() => ledgerStore.allComBankList)
const dataFilter = computed(() => ledgerStore.bankTransactionFilter)
const bankTransactionCount = computed(() => ledgerStore.bankTransactionCount)

provide('affiliates', affiliates)
provide('comAccounts', comAccounts)
provide('transferFeePk', transferFeePk)
provide('allComBankList', allComBankList)
provide('bankTransactionCount', bankTransactionCount)

const fetchBankCodeList = () => ledgerStore.fetchBankCodeList()
const fetchAffiliateList = () => ledgerStore.fetchAffiliateList()
const fetchCompanyAccounts = () => ledgerStore.fetchCompanyAccounts()
const fetchComBankAccList = (pk: number) => ledgerStore.fetchComBankAccList(pk)
const fetchAllComBankAccList = (pk: number) => ledgerStore.fetchAllComBankAccList(pk)

const fetchBankTransactionList = (payload: Filter) => ledgerStore.fetchBankTransactionList(payload)
const findBankTransactionPage = (highlightId: number, filters: Filter) =>
  ledgerStore.findBankTransactionPage(highlightId, filters)
const fetchComLedgerCalc = (com: number) => ledgerStore.fetchComLedgerCalculation(com)

const pageSelect = (page: number) => listControl.value?.listFiltering(page)

const listLoadedForCompany = ref<number | null>(null)
const isListRoute = () => route.name === '본사 거래 내역'

const listFiltering = async (payload: Filter) => {
  // 필터링 시 query string 정리
  clearQueryString()
  if (company.value) {
    payload.company = company.value
    await fetchBankTransactionList(payload)
    listLoadedForCompany.value = company.value
  }
}

const dataSetup = async (pk: number, withTransactions = isListRoute()) => {
  // 거래 목록 조회 전에 필터의 company 설정
  ledgerStore.bankTransactionFilter.company = pk
  // 서로 독립적인 호출은 병렬로 실행
  await Promise.all([
    fetchCompany(pk),
    fetchAllDepartList(pk),
    fetchComBankAccList(pk),
    fetchAllComBankAccList(pk),
  ])
  if (withTransactions) {
    await Promise.all([fetchBankTransactionList({ company: pk }), fetchComLedgerCalc(pk)])
    listLoadedForCompany.value = pk
  } else {
    await fetchComLedgerCalc(pk)
  }
}

const dataReset = () => {
  comStore.allDepartList = []
  comStore.removeCompany()
  ledgerStore.comBankList = []
  ledgerStore.allComBankList = []
  ledgerStore.bankTransactionList = []
  ledgerStore.bankTransactionCount = 0
  ledgerStore.bankTransactionFilter = { company: null }
  listLoadedForCompany.value = null
}

const comSelect = async (target: number | null, skipClearQuery = false) => {
  // 회사 변경 시 query string 정리 (URL 파라미터로부터 자동 전환하는 경우는 제외)
  if (!skipClearQuery) {
    clearQueryString()
  }
  dataReset()
  if (target) {
    await dataSetup(target)
  }
}

// Query string 정리 함수
const clearQueryString = () => {
  if (route.query.highlight_id) {
    // highlight_id만 제거하고 나머지 query(company 등)는 보존
    const rest = { ...route.query }
    delete rest.highlight_id
    router
      .replace({
        name: route.name,
        params: route.params,
        query: rest,
      })
      .catch(() => {
        // 같은 경로로의 이동에서 발생하는 NavigationDuplicated 에러 무시
      })
  }
}

const scrollToHighlight = async () => {
  if (highlightId.value) {
    await nextTick()
    const element = document.querySelector(`[data-cash-id="${highlightId.value}"]`)
    if (element) {
      element.scrollIntoView({ behavior: 'smooth', block: 'center' })
      // highlightId는 computed이므로 URL 파라미터가 있는 동안 자동으로 유지됩니다
    }
  }
}

const loadHighlightPage = async () => {
  if (highlightId.value && company.value) {
    try {
      // 현재 필터 조건으로 해당 항목이 몇 번째 페이지에 있는지 찾기
      const targetPage = await findBankTransactionPage(highlightId.value, {
        ...dataFilter.value,
        company: company.value,
        limit: PAGE_SIZE,
      })
      // 해당 페이지로 이동 (1페이지여도 page 값 명시적 설정)
      ledgerStore.bankTransactionFilter.page = targetPage
      await fetchBankTransactionList({
        ...dataFilter.value,
        company: company.value,
      })
      listLoadedForCompany.value = company.value
    } catch (error) {
      console.error('Error finding highlight page:', error)
    }
  }
}

const loading = ref(true)
onBeforeMount(async () => {
  try {
    const targetCompanyId = urlCompanyId.value || company.value || comStore.initComId
    if (urlCompanyId.value && urlCompanyId.value !== company.value) {
      dataReset()
    }

    await Promise.all([fetchBankCodeList(), fetchAffiliateList(), fetchCompanyAccounts()])

    if (targetCompanyId) {
      if (highlightId.value && isListRoute()) {
        await dataSetup(targetCompanyId, false)
        await loadHighlightPage()
      } else {
        await dataSetup(targetCompanyId)
      }
      if (isListRoute()) {
        await scrollToHighlight()
      }
    }
  } catch (err) {
    console.error('Error loading page:', err)
    message('warning', '알림!', '페이지 로딩 중 에러가 발생하였습니다.')
  } finally {
    loading.value = false
  }
})

watch(
  () => ledgerStore.bankTransactionList,
  list => {
    if (
      company.value &&
      ledgerStore.bankTransactionFilter.company === company.value &&
      list.length > 0
    ) {
      listLoadedForCompany.value = company.value
    }
  },
)

watch(
  () => route.name,
  async (newName, oldName) => {
    if (newName === '본사 거래 내역' && oldName && oldName !== '본사 거래 내역' && company.value) {
      if (highlightId.value) {
        await loadHighlightPage()
        await scrollToHighlight()
      } else if (listLoadedForCompany.value !== company.value) {
        await fetchBankTransactionList({ ...dataFilter.value, company: company.value })
        listLoadedForCompany.value = company.value
      }
    }
  },
)

// 다른 라우트로 이동 시 query string 정리
onBeforeRouteLeave(() => {
  clearQueryString()
})
</script>

<template>
  <ComLedgerAuthGuard>
    <Loading v-model:active="loading" />
    <ContentHeader
      :page-title="pageTitle"
      :nav-menu="navMenu"
      selector="CompanySelect"
      @com-select="comSelect"
    />
    <ContentBody>
      <CCardBody class="pb-5">
        <div v-if="route.name === '본사 거래 내역'">
          <ListController
            ref="listControl"
            :company="company as number"
            :data-filter="dataFilter"
            @list-filtering="listFiltering"
          />

          <AddTransaction
            v-if="canComLedgerCreate"
            :company="company as number"
          />

          <TableTitleRow
            title="본사 입출금 관리"
            color="indigo"
            excel
            :url="excelUrl"
            filename="본사_출납내역.xls"
            :disabled="!company"
          />
          <TransactionList
            :company="company as number"
            :highlight-id="highlightId ?? undefined"
            :current-page="dataFilter.page || 1"
            @page-select="pageSelect"
          />
        </div>

        <div
          v-else-if="
            route.name === '본사 거래 내역 - 수정' || route.name === '본사 거래 내역 - 생성'
          "
        >
          <TransForm :company="company as number" />
        </div>
      </CCardBody>
    </ContentBody>
  </ComLedgerAuthGuard>
</template>
