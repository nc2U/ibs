<script lang="ts" setup>
import { computed, onBeforeMount, type PropType, reactive, ref, watch } from 'vue'
import { isValidate } from '@/utils/helper'
import { usePerms } from '@/composables/usePerms'
import { useProject } from '@/store/pinia/project'
import { useSite } from '@/store/pinia/project_site'
import { type AddressData, callAddress } from '@/components/DaumPostcode/address'
import type { SimpleSite, SiteOwner } from '@/store/types/project'
import DaumPostcode from '@/components/DaumPostcode/index.vue'
import DatePicker from '@/components/DatePicker/DatePicker.vue'
import ConfirmModal from '@/components/Modals/ConfirmModal.vue'
import AlertModal from '@/components/Modals/AlertModal.vue'
import Multiselect from '@/components/MultiSelect/index.vue'

const props = defineProps({
  owner: { type: Object as PropType<SiteOwner>, default: null },
  project: { type: Number, default: undefined },
})

const emit = defineEmits(['multi-submit', 'on-delete', 'close'])

const { can, PERM } = usePerms()
const canSiteCreate = computed(() => can(PERM.SITE_CREATE))
const canSiteUpdate = computed(() => can(PERM.SITE_UPDATE))
const canSiteDelete = computed(() => can(PERM.SITE_DELETE))
const canSiteManage = computed(() => (!props.owner ? canSiteCreate.value : canSiteUpdate.value))

const refDelModal = ref()
const refAlertModal = ref()
const refPostCode = ref()

const address2 = ref()

const validated = ref(false)

type SiteOwnerFormData = Omit<SiteOwner, 'sites'> & {
  sites: number[]
}

const form = reactive<SiteOwnerFormData>({
  pk: null,
  project: null,
  own_sort: '1',
  owner: '',
  use_consent: false,
  date_of_birth: null,
  sites: [],
  phone1: '',
  phone2: '',
  zipcode: '',
  address1: '',
  address2: '',
  address3: '',
  own_sort_desc: '',
  note: '',
})

const own_sort_select = [
  { val: '1', text: '개인' },
  { val: '2', text: '법인' },
  { val: '3', text: '국공유지' },
]

const projectStore = useProject()
const currProject = computed(() => projectStore.currentProject)
const project = computed(() => props.project || projectStore.project?.pk || currProject.value)

const siteStore = useSite()
const getSites = computed(() => siteStore.getSites)

const sortIds = (ids: number[]) => [...ids].sort((x, y) => x - y)

const formsCheck = computed(() => {
  if (props.owner) {
    if (!canSiteUpdate.value) return true
    const a = form.own_sort === props.owner.own_sort
    const b = form.owner === props.owner.owner
    const c = form.use_consent === props.owner.use_consent
    const d = form.date_of_birth === props.owner.date_of_birth
    const e =
      JSON.stringify(sortIds(form.sites)) ===
      JSON.stringify(sortIds(props.owner.sites.map((s: SimpleSite) => s.site)))
    const f = form.phone1 === props.owner.phone1
    const g = form.phone2 === props.owner.phone2
    const h = form.zipcode === props.owner.zipcode
    const i = form.address1 === props.owner.address1
    const j = form.address2 === props.owner.address2
    const k = form.address3 === props.owner.address3
    const l = form.note === props.owner.note

    return a && b && c && d && e && f && g && h && i && j && k && l
  }
  return false
})

const isFormValid = computed(() => {
  return Boolean(form.owner?.trim()) && Array.isArray(form.sites) && form.sites.length > 0
})

const addressCallback = (data: AddressData) => {
  const { formNum, zipcode, address1, address3 } = callAddress(data)
  if (formNum === 1) {
    form.zipcode = zipcode
    form.address1 = address1
    form.address2 = ''
    form.address3 = address3
    address2.value?.$el?.nextElementSibling?.focus?.()
  }
}

const onSubmit = (event: Event) => {
  if (isValidate(event) || !isFormValid.value) {
    validated.value = true
  } else {
    if (canSiteManage.value) multiSubmit(form)
    else refAlertModal.value?.callModal()
    validated.value = false
  }
}

const multiSubmit = (multiPayload: SiteOwnerFormData) => {
  emit('multi-submit', {
    ...multiPayload,
    date_of_birth: multiPayload.date_of_birth || null,
  } as unknown as SiteOwner)
}

const deleteObject = () => {
  if (!props.owner?.pk || !props.owner?.project) return
  emit('on-delete', { pk: props.owner.pk, project: props.owner.project })
  refDelModal.value?.close()
}

const deleteConfirm = () => {
  if (canSiteDelete.value) refDelModal.value?.callModal()
  else refAlertModal.value?.callModal()
}

const dataSetup = () => {
  validated.value = false

  if (props.owner) {
    form.pk = props.owner.pk
    form.project = props.owner.project
    form.own_sort = props.owner.own_sort
    form.owner = props.owner.owner
    form.use_consent = props.owner.use_consent
    form.date_of_birth = props.owner.date_of_birth
    form.sites = props.owner.sites.map((s: SimpleSite) => s.site)
    form.phone1 = props.owner.phone1
    form.phone2 = props.owner.phone2
    form.zipcode = props.owner.zipcode
    form.address1 = props.owner.address1
    form.address2 = props.owner.address2
    form.address3 = props.owner.address3
    form.own_sort_desc = props.owner.own_sort_desc
    form.note = props.owner.note
  } else {
    form.pk = null
    form.project = project.value
    form.own_sort = '1'
    form.owner = ''
    form.use_consent = false
    form.date_of_birth = null
    form.sites = []
    form.phone1 = ''
    form.phone2 = ''
    form.zipcode = ''
    form.address1 = ''
    form.address2 = ''
    form.address3 = ''
    form.own_sort_desc = ''
    form.note = ''
  }
}

watch(() => props.owner, dataSetup, { deep: true })

onBeforeMount(() => dataSetup())
</script>

<template>
  <CForm class="needs-validation" novalidate :validated="validated" @submit.prevent="onSubmit">
    <CModalBody class="p-4">
      <div>
        <CRow class="mb-3">
          <CCol sm="6">
            <CRow>
              <CFormLabel class="col-sm-4 col-form-label">소유구분</CFormLabel>
              <CCol sm="8">
                <CFormSelect v-model="form.own_sort" :disabled="!canSiteManage">
                  <option v-for="sort in own_sort_select" :key="sort.val" :value="sort.val">
                    {{ sort.text }}
                  </option>
                </CFormSelect>
              </CCol>
            </CRow>
          </CCol>

          <CCol sm="6">
            <CRow>
              <CFormLabel class="col-sm-4 col-form-label">사용동의</CFormLabel>
              <CCol sm="8" class="pt-2">
                <CFormSwitch
                  id="use-consent"
                  v-model="form.use_consent"
                  label="토지사용 동의(승낙) 여부"
                  :disabled="!owner || !canSiteManage"
                />
              </CCol>
            </CRow>
          </CCol>
        </CRow>

        <CRow class="mb-3">
          <CCol sm="6">
            <CRow>
              <CFormLabel class="col-sm-4 col-form-label required">소유자</CFormLabel>
              <CCol sm="8">
                <CFormInput
                  v-model="form.owner"
                  maxlength="20"
                  required
                  placeholder="소유자"
                  :disabled="!canSiteManage"
                />
              </CCol>
            </CRow>
          </CCol>

          <CCol sm="6">
            <CRow>
              <CFormLabel class="col-sm-4 col-form-label">생년월일</CFormLabel>
              <CCol sm="8">
                <DatePicker
                  v-model="form.date_of_birth"
                  maxlength="10"
                  :required="false"
                  placeholder="생년월일"
                  :disabled="!canSiteManage"
                />
              </CCol>
            </CRow>
          </CCol>
        </CRow>

        <CRow class="mb-3">
          <CCol sm="12">
            <CRow>
              <CFormLabel class="col-sm-2 col-form-label required">소유부지</CFormLabel>
              <CCol sm="10">
                <Multiselect
                  v-model="form.sites"
                  :options="getSites"
                  placeholder="소유부지 :: 필수 입력"
                  :disabled="!canSiteManage"
                  :attrs="form.sites.length ? {} : { required: true }"
                />
              </CCol>
            </CRow>
          </CCol>
        </CRow>

        <CRow class="mb-3">
          <CCol sm="6">
            <CRow>
              <CFormLabel class="col-sm-4 col-form-label">주 연락처</CFormLabel>
              <CCol sm="8">
                <input
                  v-model="form.phone1"
                  v-maska
                  data-maska="['###-###-####', '###-####-####']"
                  class="form-control"
                  maxlength="13"
                  placeholder="주 연락처"
                  :disabled="!canSiteManage"
                />
              </CCol>
            </CRow>
          </CCol>

          <CCol sm="6">
            <CRow>
              <CFormLabel class="col-sm-4 col-form-label">보조 연락처</CFormLabel>
              <CCol sm="8">
                <input
                  v-model="form.phone2"
                  v-maska
                  data-maska="['###-###-####', '###-####-####']"
                  class="form-control"
                  maxlength="13"
                  placeholder="보조 연락처"
                  :disabled="!canSiteManage"
                />
              </CCol>
            </CRow>
          </CCol>
        </CRow>

        <CRow class="mb-3">
          <CCol sm="12">
            <CRow>
              <CFormLabel class="col-sm-2 col-form-label">주소</CFormLabel>
              <CCol sm="3">
                <CInputGroup>
                  <CInputGroupText
                    style="cursor: pointer"
                    @click="canSiteManage && refPostCode.initiate()"
                  >
                    우편번호
                  </CInputGroupText>
                  <CFormInput
                    v-model="form.zipcode"
                    v-maska
                    data-maska="#####"
                    placeholder="우편번호"
                    maxlength="5"
                    :disabled="!canSiteManage"
                    @focus="canSiteManage && refPostCode.initiate()"
                  />
                  <CFormFeedback invalid>우편번호를 입력하세요.</CFormFeedback>
                </CInputGroup>
              </CCol>
              <CCol sm="7">
                <CFormInput
                  v-model="form.address1"
                  maxlength="35"
                  placeholder="메인 주소"
                  :disabled="!canSiteManage"
                  @click="canSiteManage && refPostCode.initiate()"
                />
              </CCol>
            </CRow>
          </CCol>
        </CRow>

        <CRow class="mb-3">
          <CCol sm="12">
            <CRow>
              <CFormLabel class="col-sm-2 col-form-label"></CFormLabel>
              <CCol sm="5">
                <CFormInput
                  ref="address2"
                  v-model="form.address2"
                  maxlength="50"
                  placeholder="상세 주소"
                  :disabled="!canSiteManage"
                />
              </CCol>
              <CCol sm="5">
                <CFormInput
                  v-model="form.address3"
                  maxlength="30"
                  placeholder="나머지 주소"
                  :disabled="!canSiteManage"
                />
              </CCol>
            </CRow>
          </CCol>
        </CRow>

        <CRow class="mb-3">
          <CCol sm="12">
            <CRow>
              <CFormLabel class="col-sm-2 col-form-label">주요 상담 기록</CFormLabel>
              <CCol sm="10">
                <CFormTextarea
                  v-model="form.note"
                  rows="4"
                  placeholder="주요 상담 기록"
                  :disabled="!canSiteManage"
                />
              </CCol>
            </CRow>
          </CCol>
        </CRow>
      </div>
    </CModalBody>

    <CModalFooter>
      <slot name="footer">
        <v-btn
          v-if="canSiteManage"
          type="submit"
          size="small"
          :color="owner ? 'success' : 'primary'"
          :disabled="formsCheck || !isFormValid"
        >
          저장
        </v-btn>
        <v-btn
          v-if="owner && canSiteDelete"
          size="small"
          type="button"
          color="warning"
          @click="deleteConfirm"
        >
          삭제
        </v-btn>
        <v-btn type="button" size="small" color="light" flat @click="$emit('close')">닫기</v-btn>
      </slot>
    </CModalFooter>

    <DaumPostcode ref="refPostCode" @address-callback="addressCallback" />
  </CForm>

  <ConfirmModal ref="refDelModal">
    <template #header>부지 소유자 정보 삭제</template>
    <template #default>
      삭제한 데이터는 복구할 수 없습니다. 해당 부지 소유자 정보를 삭제하시겠습니까?
    </template>
    <template #footer>
      <v-btn color="warning" size="small" @click="deleteObject">삭제</v-btn>
    </template>
  </ConfirmModal>

  <AlertModal ref="refAlertModal" />
</template>
