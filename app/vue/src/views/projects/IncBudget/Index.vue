<script lang="ts" setup>
import { computed, onBeforeMount, provide, ref, watch } from 'vue'
import { navMenu, pageTitle } from '@/views/projects/_menu/headermixin3'
import { useProject } from '@/store/pinia/project'
import { useContract } from '@/store/pinia/contract'
import { useProLedger } from '@/store/pinia/proLedger.ts'
import { useProjectData } from '@/store/pinia/project_data'
import { usePerms } from '@/composables/usePerms.ts'
import type { ProIncBudget, Project } from '@/store/types/project'
import type { ProAccountFilter } from '@/store/types/proLedger.ts'
import Loading from '@/components/Loading/Index.vue'
import ContentHeader from '@/layouts/ContentHeader/Index.vue'
import ContentBody from '@/layouts/ContentBody/Index.vue'
import ProjectAuthGuard from '@/components/AuthGuard/ProjectAuthGuard.vue'
import BudgetAddForm from '@/views/projects/IncBudget/components/BudgetAddForm.vue'
import BudgetFormList from '@/views/projects/IncBudget/components/BudgetFormList.vue'

const { can, PERM } = usePerms()
const canProjectUpdate = computed(() => can(PERM.PROJECT_UPDATE) || can(PERM.LEDGER_UPDATE) || can(PERM.LEDGER_MANAGE))

const projStore = useProject()
const project = computed(() => (projStore.project as Project | null)?.pk)

const pLedgerStore = useProLedger()
const allProAccount = computed(() => pLedgerStore.proAccounts)
const fetchProjectAccounts = (payload: ProAccountFilter) =>
  pLedgerStore.fetchProjectAccounts(payload)

const contStore = useContract()
const getOrderGroups = computed(() => contStore.getOrderGroups)

const pDataStore = useProjectData()
const getTypes = computed(() => pDataStore.getTypes)

provide('accountList', allProAccount)
provide('orderGroups', getOrderGroups)
provide('unitTypes', getTypes)

const fetchIncBudgetList = (pj: number) => projStore.fetchIncBudgetList(pj)
const createIncBudget = (payload: ProIncBudget) => projStore.createIncBudget(payload)
const updateIncBudget = (payload: ProIncBudget) => projStore.updateIncBudget(payload)
const deleteIncBudget = (pk: number, project: number) => projStore.deleteIncBudget(pk, project)

const fetchOrderGroupList = (proj: number) => contStore.fetchOrderGroupList(proj)
const fetchTypeList = (proj: number) => pDataStore.fetchTypeList(proj)

const onSubmit = (payload: Omit<ProIncBudget, 'pk' | 'project'>) => {
  if (project.value) {
    createIncBudget({
      project: project.value,
      ...payload,
    })
  }
}

const onUpdateBudget = (payload: ProIncBudget) => {
  if (project.value) {
    updateIncBudget({
      ...payload,
      project: project.value,
    })
  }
}

const onDeleteBudget = (pk: number) => {
  if (project.value) deleteIncBudget(pk, project.value)
}

const dataSetup = async (pk: number) => {
  await Promise.all([fetchOrderGroupList(pk), fetchTypeList(pk), fetchIncBudgetList(pk)])
}

const dataReset = () => {
  contStore.orderGroupList = []
  pDataStore.unitTypeList = []
  projStore.proIncBudgetList = []
}

watch(
  () => project.value,
  newProjId => {
    dataReset()
    if (newProjId) dataSetup(newProjId)
  },
)

const loading = ref(true)
onBeforeMount(async () => {
  await fetchProjectAccounts({ direction: 'deposit', is_active: true, is_payment: true })
  if (project.value) await dataSetup(project.value)
  loading.value = false
})
</script>

<template>
  <ProjectAuthGuard>
    <Loading v-model:active="loading" />
    <ContentHeader :page-title="pageTitle" :nav-menu="navMenu" selector="ProjectSelect" />

    <ContentBody>
      <CCardBody class="pb-5">
        <BudgetAddForm v-if="canProjectUpdate" :disabled="!project" @on-submit="onSubmit" />
        <BudgetFormList @on-update="onUpdateBudget" @on-delete="onDeleteBudget" />
      </CCardBody>
    </ContentBody>
  </ProjectAuthGuard>
</template>
