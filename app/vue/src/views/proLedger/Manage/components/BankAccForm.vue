<script lang="ts" setup>
import { ref, reactive, computed, onMounted, watch } from 'vue'
import { usePerms } from '@/composables/usePerms.ts'
import { useProject } from '@/store/pinia/project'
import { useProLedger } from '@/store/pinia/proLedger.ts'
import { isValidate } from '@/utils/helper'
import type { ProjectBank } from '@/store/types/proLedger.ts'
import DatePicker from '@/components/DatePicker/DatePicker.vue'
import ConfirmModal from '@/components/Modals/ConfirmModal.vue'
import AlertModal from '@/components/Modals/AlertModal.vue'

interface Props {
  bankAcc?: ProjectBank | null
  project?: number | null
  isImprest?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  bankAcc: null,
  project: null,
  isImprest: false,
})
const emit = defineEmits(['on-bank-create', 'on-bank-update'])

const projStore = useProject()
const proLedgerStore = useProLedger()
const targetProject = computed(() => props.project ?? projStore.project?.pk ?? null)

const { can, canGlobal, PERM } = usePerms()
const canLedgerManage = computed(() => {
  const projId = props.bankAcc?.project ?? targetProject.value
  return (projId ? can(PERM.LEDGER_MANAGE, projId) : can(PERM.LEDGER_MANAGE)) || canGlobal(PERM.LEDGER_MANAGE)
})

const refConfirmModal = ref()
const refAlertModal = ref()

const validated = ref(false)

const form = reactive<ProjectBank>({
  pk: null,
  project: null,
  bankcode: null,
  alias_name: '',
  number: '',
  holder: '',
  open_date: null,
  note: '',
  is_hide: false,
  inactive: false,
  directpay: false,
  is_imprest: props.isImprest,
})

const formsCheck = computed(() => {
  if (props.bankAcc) {
    const a = (form.bankcode || null) === (props.bankAcc.bankcode ?? null)
    const b = form.alias_name === props.bankAcc.alias_name
    const c = form.number === props.bankAcc.number
    const d = form.holder === props.bankAcc.holder
    const e = (form.open_date || null) === (props.bankAcc.open_date ?? null)
    const f = form.note === props.bankAcc.note
    const g = form.is_hide === props.bankAcc.is_hide
    const h = form.inactive === props.bankAcc.inactive
    const i = form.directpay === props.bankAcc.directpay
    const j = form.is_imprest === props.bankAcc.is_imprest

    return a && b && c && d && e && f && g && h && i && j
  } else return false
})

const bankCodeList = computed(() => proLedgerStore.bankCodeList)

const onSubmit = (event: Event) => {
  if (isValidate(event)) {
    validated.value = true
  } else if (!form.alias_name.trim()) {
    form.alias_name = ''
    validated.value = true
  } else {
    if (!props.bankAcc && !targetProject.value) {
      refAlertModal.value?.callModal('오류', '프로젝트가 선택되지 않았습니다.')
      validated.value = false
      return
    }
    if (canLedgerManage.value) {
      refConfirmModal.value?.callModal()
    } else refAlertModal.value?.callModal()
    validated.value = false
  }
}

const formDataReset = () => {
  form.pk = null
  form.project = targetProject.value
  form.bankcode = null
  form.alias_name = ''
  form.number = ''
  form.holder = ''
  form.open_date = null
  form.note = ''
  form.is_hide = false
  form.inactive = false
  form.directpay = false
  form.is_imprest = props.isImprest
  validated.value = false
}

const formDataSetup = () => {
  if (props.bankAcc) {
    form.pk = props.bankAcc.pk
    form.project = props.bankAcc.project
    form.bankcode = props.bankAcc.bankcode
    form.alias_name = props.bankAcc.alias_name
    form.number = props.bankAcc.number
    form.holder = props.bankAcc.holder
    form.open_date = props.bankAcc.open_date
    form.note = props.bankAcc.note
    form.is_hide = props.bankAcc.is_hide
    form.inactive = props.bankAcc.inactive
    form.directpay = props.bankAcc.directpay
    form.is_imprest = props.bankAcc.is_imprest
  } else {
    formDataReset()
  }
}

const onBankAccSubmit = () => {
  const payload: ProjectBank = {
    ...form,
    project: form.project ?? targetProject.value,
  }
  if (props.bankAcc) {
    emit('on-bank-update', payload)
    refConfirmModal.value?.close()
  } else {
    emit('on-bank-create', payload)
    refConfirmModal.value?.close()
    formDataReset()
  }
}

watch(
  () => [props.bankAcc, props.project, props.isImprest],
  () => formDataSetup(),
  { immediate: true },
)

onMounted(async () => {
  if (!proLedgerStore.bankCodeList.length) {
    await proLedgerStore.fetchBankCodeList()
  }
})
</script>

<template>
  <CForm class="needs-validation" novalidate :validated="validated" @submit.prevent="onSubmit">
    <CModalBody class="p-4">
      <div>
        <CRow class="mb-3">
          <CCol sm="6">
            <CRow>
              <CFormLabel class="col-sm-4 col-form-label">거래은행</CFormLabel>
              <CCol sm="8">
                <CFormSelect
                  :model-value="form.bankcode != null ? String(form.bankcode) : ''"
                  required
                  @update:model-value="val => (form.bankcode = val ? Number(val) : null)"
                >
                  <option value="">---------</option>
                  <option v-for="bank in bankCodeList" :key="bank.pk" :value="bank.pk">
                    {{ bank.name }}
                  </option>
                </CFormSelect>
              </CCol>
            </CRow>
          </CCol>
        </CRow>

        <CRow class="mb-3">
          <CCol sm="6">
            <CRow>
              <CFormLabel class="col-sm-4 col-form-label"> 계좌별칭</CFormLabel>
              <CCol sm="8">
                <CFormInput
                  v-model="form.alias_name"
                  maxlength="20"
                  placeholder="계좌별칭"
                  required
                />
              </CCol>
            </CRow>
          </CCol>
          <CCol sm="6">
            <CRow>
              <CFormLabel class="col-sm-4 col-form-label"> 계좌번호</CFormLabel>
              <CCol sm="8">
                <CFormInput v-model="form.number" maxlength="30" placeholder="계좌번호" />
              </CCol>
            </CRow>
          </CCol>
        </CRow>

        <CRow class="mb-3">
          <CCol sm="6">
            <CRow>
              <CFormLabel class="col-sm-4 col-form-label"> 예금주</CFormLabel>
              <CCol sm="8">
                <CFormInput v-model="form.holder" maxlength="20" placeholder="예금주" />
              </CCol>
            </CRow>
          </CCol>
          <CCol sm="6">
            <CRow>
              <CFormLabel class="col-sm-4 col-form-label">개설일자</CFormLabel>
              <CCol sm="8">
                <DatePicker v-model="form.open_date" maxlength="10" placeholder="개설일자" />
              </CCol>
            </CRow>
          </CCol>
        </CRow>

        <CRow class="mb-3">
          <CCol sm="12">
            <CRow>
              <CFormLabel class="col-sm-2 col-form-label">비고</CFormLabel>
              <CCol sm="10">
                <CFormTextarea v-model="form.note" maxlength="50" placeholder="비고" />
              </CCol>
            </CRow>
          </CCol>
        </CRow>

        <CRow class="mb-3">
          <CCol sm="6">
            <CRow>
              <CFormLabel class="col-sm-4 col-form-label"></CFormLabel>
              <CCol sm="8">
                <div class="d-inline-block">
                  <v-switch
                    v-model="form.is_imprest"
                    label="운영비용 계좌"
                    color="success"
                    hide-details
                  />
                  <v-tooltip activator="parent" location="start">운영비용(전도금) 계좌</v-tooltip>
                </div>
              </CCol>
            </CRow>
          </CCol>

          <CCol sm="6">
            <CRow>
              <CFormLabel class="col-sm-4 col-form-label"></CFormLabel>
              <CCol sm="8">
                <div class="d-inline-block">
                  <v-switch
                    v-model="form.directpay"
                    label="용역비 직불 계좌"
                    color="info"
                    hide-details
                  />
                  <v-tooltip activator="parent" location="start"> 용역비 직불 계좌</v-tooltip>
                </div>
              </CCol>
            </CRow>
          </CCol>
        </CRow>

        <CRow class="mb-3">
          <CCol sm="6">
            <CRow>
              <CFormLabel class="col-sm-4 col-form-label"></CFormLabel>
              <CCol sm="8">
                <div class="d-inline-block">
                  <v-switch
                    v-model="form.is_hide"
                    label="입출금 등록시 숨김"
                    color="indigo"
                    hide-details
                  />
                  <v-tooltip activator="parent" location="end">
                    입출금 등록 시 이 계좌 항목을 숨김.
                  </v-tooltip>
                </div>
              </CCol>
            </CRow>
          </CCol>

          <CCol sm="6">
            <CRow>
              <CFormLabel class="col-sm-4 col-form-label"></CFormLabel>
              <CCol sm="8">
                <div class="d-inline-block">
                  <v-switch
                    v-model="form.inactive"
                    label="사용종료 계좌"
                    color="danger"
                    hide-details
                  />
                  <v-tooltip activator="parent" location="start">
                    해지된 계좌로 내역만 확인 가능.
                  </v-tooltip>
                </div>
              </CCol>
            </CRow>
          </CCol>
        </CRow>

        <CRow>
          <CCol sm="12" class="text-end pt-1">
            <v-btn
              :color="bankAcc ? 'success' : 'primary'"
              type="submit"
              :disabled="!canLedgerManage || formsCheck"
            >
              거래계좌 정보 <span v-if="bankAcc">저장</span><span v-else>추가</span>하기
            </v-btn>
          </CCol>
        </CRow>
      </div>
    </CModalBody>
  </CForm>

  <ConfirmModal ref="refConfirmModal">
    <template #header>
      거래계좌 정보 <span v-if="bankAcc">저장</span><span v-else>추가</span>
    </template>
    <template #default>
      거래계좌 정보를 <span v-if="bankAcc">저장</span><span v-else>추가</span>하시겠습니까?
    </template>
    <template #footer>
      <v-btn size="small" :color="bankAcc ? 'success' : 'primary'" @click="onBankAccSubmit">저장</v-btn>
    </template>
  </ConfirmModal>

  <AlertModal ref="refAlertModal" />
</template>
