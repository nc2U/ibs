import api from '@/api'
import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import { useAccount } from '@/store/pinia/account'
import { useWork } from '@/store/pinia/work_project'
import { usePermission } from '@/store/pinia/work_permission'
import { errorHandle, message } from '@/utils/helper'
import {
  type ExecAmountToBudget,
  type LedgerExecAmountToBudget,
  type ProIncBudget,
  type Project,
  type ProOutBudget,
  type StatusOutBudget,
} from '@/store/types/project'

export const useProject = defineStore('project', () => {
  const accountStore = useAccount()
  const workStore = useWork()
  const permStore = usePermission()

  // states & getters
  const projectList = ref<Project[]>([])
  const projectsCount = ref(0)
  const allowedIpIds = computed(() => new Set(workStore.myProjects.map(mp => mp.pk)))
  const allowed_projects = computed(() =>
    workStore.myProjects
      .map(mp => mp.project)
      .filter((pk): pk is number => pk !== null && pk !== undefined),
  )
  const projSelect = computed(() => {
    const getProject =
      accountStore.superAuth || accountStore.workManager
        ? projectList.value
        : projectList.value.filter(
            (p: Project) =>
              (p.pk && allowed_projects.value.includes(p.pk)) ||
              (p.issue_project && allowedIpIds.value.has(p.issue_project)),
          )

    return getProject.map((p: Project) => ({ value: p.pk, label: p.name }))
  })

  const getProjects = computed(() =>
    projectList.value.map((p: Project) => ({ value: p.pk, label: p.name })),
  )

  // actions
  const fetchProjectList = (status: '' | '1' | '9' = '1') =>
    api
      .get(`/project/?issue_project__status=${status}&limit=500`)
      .then(res => {
        projectList.value = res.data.results
        projectsCount.value = res.data.count
      })
      .catch(err => errorHandle(err))

  // states & getters
  const project = ref<Project | null>(null)
  const isProjectClosed = computed(() => workStore.currentProject?.status === '2')

  const currentProject = computed(
    () => project.value?.pk || Number(localStorage.getItem('curr-project')),
  )

  let pendingProjectFetch: { pk: number; promise: Promise<void> } | null = null

  // actions
  const fetchProject = (pk: number) => {
    if (pendingProjectFetch && pendingProjectFetch.pk === pk) {
      return pendingProjectFetch.promise
    }
    const promise = api
      .get(`/project/${pk}/`)
      .then(async res => {
        if (res.data.issue_project_slug) {
          await workStore.fetchIssueProject(res.data.issue_project_slug)
        } else {
          workStore.removeIssueProject()
          permStore.setProjectPermissions([])
          permStore.setProjectRole(null)
        }
        project.value = res.data
      })
      .catch(err => errorHandle(err))
      .finally(() => {
        if (pendingProjectFetch?.pk === pk) {
          pendingProjectFetch = null
        }
      })
    pendingProjectFetch = { pk, promise }
    return promise
  }

  const removeProject = () => {
    pendingProjectFetch = null
    project.value = null
    proIncBudgetList.value = []
    proOutBudgetList.value = []
    statusOutBudgetList.value = []
    execAmountList.value = []
    ledgerExecAmountList.value = []
    workStore.removeIssueProject()
    permStore.setProjectPermissions([])
    permStore.setProjectRole(null)
  }

  const createProject = (payload: Project): Promise<boolean> =>
    api
      .post('/project/', payload)
      .then(res =>
        fetchProjectList().then(() =>
          fetchProject(res.data.pk).then(() => {
            message()
            return true
          }),
        ),
      )
      .catch(err => {
        errorHandle(err)
        return false
      })

  const updateProject = (payload: Project): Promise<boolean> =>
    api
      .put(`/project/${payload.pk}/`, payload)
      .then(res =>
        fetchProject(res.data.pk).then(() => {
          message()
          return true
        }),
      )
      .catch(err => {
        errorHandle(err)
        return false
      })

  const deleteProject = (pk: number) =>
    api
      .delete(`/project/${pk}/`)
      .then(() =>
        fetchProjectList().then(() => message('warning', '', '해당 오브젝트가 삭제되었습니다.')),
      )
      .catch(err => errorHandle(err))

  // states & getters
  const proIncBudgetList = ref<ProIncBudget[]>([])
  const proIncBudget = ref<ProIncBudget | null>(null)

  // actions
  const fetchIncBudgetList = (project: number) =>
    api
      .get(`/inc-budget/?project=${project}&limit=100`)
      .then(res => (proIncBudgetList.value = res.data.results))
      .catch(err => errorHandle(err))

  const fetchIncBudget = (pk: number) =>
    api
      .get(`/inc-budget/${pk}/`)
      .then(res => (proIncBudget.value = res.data))
      .catch(err => errorHandle(err))

  const createIncBudget = (payload: ProIncBudget) =>
    api
      .post('/inc-budget/', payload)
      .then(res =>
        fetchIncBudgetList(res.data.project).then(() =>
          fetchIncBudget(res.data.pk).then(() => message()),
        ),
      )
      .catch(err => errorHandle(err))

  const updateIncBudget = (payload: ProIncBudget) =>
    api
      .put(`/inc-budget/${payload.pk}/`, payload)
      .then(res =>
        fetchIncBudgetList(res.data.project).then(() =>
          fetchIncBudget(res.data.pk).then(() => message()),
        ),
      )
      .catch(err => errorHandle(err))

  const patchIncBudgetList = (project: number, pk: number, budget: number) =>
    api
      .patch(`/inc-budget/${pk}/`, { budget })
      .then(() => fetchIncBudgetList(project))
      .catch(err => errorHandle(err))

  const deleteIncBudget = (pk: number, project: number) =>
    api
      .delete(`/inc-budget/${pk}/`)
      .then(() =>
        fetchIncBudgetList(project).then(() =>
          message('warning', '', '해당 오브젝트가 삭제되었습니다.'),
        ),
      )
      .catch(err => errorHandle(err))

  // states & getters
  const proOutBudgetList = ref<ProOutBudget[]>([])
  const proOutBudget = ref<ProOutBudget | null>(null)

  // actions
  const fetchOutBudgetList = (project: number) =>
    api
      .get(`/out-budget/?project=${project}&limit=100`)
      .then(res => (proOutBudgetList.value = res.data.results))
      .catch(err => errorHandle(err))

  const fetchOutBudget = (pk: number) =>
    api
      .get(`/out-budget/${pk}/`)
      .then(res => (proOutBudget.value = res.data))
      .catch(err => errorHandle(err))

  const createOutBudget = (payload: ProOutBudget) =>
    api
      .post('/out-budget/', payload)
      .then(res =>
        fetchOutBudgetList(res.data.project).then(() =>
          fetchOutBudget(res.data.pk).then(() => message()),
        ),
      )
      .catch(err => errorHandle(err))

  const updateOutBudget = (payload: ProOutBudget) =>
    api
      .put(`/out-budget/${payload.pk}/`, payload)
      .then(res => fetchOutBudgetList(res.data.project).then(() => message()))
      .catch(err => errorHandle(err))

  const patchOutBudget = (project: number, pk: number, budget: number) =>
    api
      .patch(`/out-budget/${pk}/`, { budget })
      .then(() => fetchOutBudgetList(project))
      .catch(err => errorHandle(err))

  const deleteOutBudget = (pk: number, project: number) =>
    api
      .delete(`/out-budget/${pk}/`)
      .then(() =>
        fetchOutBudgetList(project).then(() =>
          message('warning', '', '해당 오브젝트가 삭제되었습니다.'),
        ),
      )
      .catch(err => errorHandle(err))

  // states & getters
  const statusOutBudgetList = ref<StatusOutBudget[]>([])

  // actions
  const fetchStatusOutBudgetList = (project: number, useLedger = false) =>
    api
      .get(`/status-budget/?project=${project}&use_ledger=${useLedger}&limit=500`)
      .then(res => (statusOutBudgetList.value = res.data.results))
      .catch(err => errorHandle(err))

  const patchStatusOutBudget = (
    payload: {
      project: number
      pk: number
      budget?: number
      revised_budget?: number
    },
    useLedger = false,
  ) =>
    api
      .patch(`/status-budget/${payload.pk}/`, payload)
      .then(() => fetchStatusOutBudgetList(payload.project, useLedger))
      .catch(err => errorHandle(err))

  // states & getters (ibs 기반)
  const execAmountList = ref<ExecAmountToBudget[]>([])
  // states & getters (ledger 기반)
  const ledgerExecAmountList = ref<LedgerExecAmountToBudget[]>([])

  // actions
  const fetchExecAmountList = (project: number, date = '', useLedger = false) =>
    api
      .get(`/exec-amount/?project=${project}&date=${date}&use_ledger=${useLedger}&limit=500`)
      .then(res => {
        if (useLedger) {
          ledgerExecAmountList.value = res.data.results
        } else {
          execAmountList.value = res.data.results
        }
      })
      .catch(err => errorHandle(err))

  return {
    projectList,
    projectsCount,
    allowed_projects,
    projSelect,
    getProjects,
    fetchProjectList,

    project,
    isProjectClosed,
    currentProject,
    fetchProject,
    removeProject,
    createProject,
    updateProject,
    deleteProject,

    proIncBudgetList,
    proIncBudget,
    fetchIncBudgetList,
    fetchIncBudget,
    createIncBudget,
    updateIncBudget,
    patchIncBudgetList,
    deleteIncBudget,

    proOutBudgetList,
    proOutBudget,
    fetchOutBudgetList,
    fetchOutBudget,
    createOutBudget,
    updateOutBudget,
    patchOutBudget,
    deleteOutBudget,

    statusOutBudgetList,
    fetchStatusOutBudgetList,
    patchStatusOutBudget,

    execAmountList,
    ledgerExecAmountList,
    fetchExecAmountList,
  }
})
