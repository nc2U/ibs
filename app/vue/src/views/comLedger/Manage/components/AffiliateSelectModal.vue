<script lang="ts" setup>
import { computed, inject, ref, watch, type ComputedRef } from 'vue'

interface AffiliateOption {
  value: number
  label: string
  sort?: 'company' | 'project'
  id?: number | null
}

interface Props {
  modelValue: boolean
  company?: number | null
  affiliate?: number | null
  accountName?: string
  required?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  company: null,
  affiliate: null,
  accountName: '',
  required: false,
})

interface Emits {
  (e: 'update:modelValue', value: boolean): void
  (e: 'select', affiliateId: number | null): void
}

const emit = defineEmits<Emits>()

const affiliates = inject<ComputedRef<AffiliateOption[]>>('affiliates')
const filteredAffiliates = computed(
  () =>
    affiliates?.value?.filter(
      it => !(props.company && it.sort === 'company' && it.id === props.company),
    ) ?? [],
)
const selectedAffiliate = ref<number | null>(props.affiliate)

watch(
  [() => props.modelValue, () => props.affiliate],
  ([open, newAffiliate]) => {
    if (open) {
      selectedAffiliate.value = newAffiliate
    } else {
      selectedAffiliate.value = newAffiliate
    }
  },
)

const closeModal = () => {
  selectedAffiliate.value = props.affiliate
  emit('update:modelValue', false)
}

const handleSelect = () => {
  if (props.required && !selectedAffiliate.value) return
  emit('select', selectedAffiliate.value)
  closeModal()
}

const handleCancel = () => {
  selectedAffiliate.value = props.affiliate
  closeModal()
}
</script>

<template>
  <v-dialog
    :model-value="modelValue"
    max-width="500"
    persistent
    z-index="10100"
    @update:model-value="closeModal"
  >
    <v-card>
      <v-card-title class="d-flex justify-space-between align-center bg-primary text-white">
        <span>관계회사/프로젝트 선택</span>
        <v-btn icon="mdi-close" variant="text" size="small" @click="handleCancel" />
      </v-card-title>

      <v-card-text class="pt-4">
        <div v-if="accountName" class="mb-3">
          <div class="text-caption text-grey">계정</div>
          <div class="text-body-1 fw-medium">{{ accountName }}</div>
        </div>

        <div>
          <div class="text-caption text-grey mb-2">관계회사/프로젝트</div>
          <CFormSelect
            :model-value="selectedAffiliate ? String(selectedAffiliate) : ''"
            placeholder="관계회사를 선택하세요"
            class="mb-2"
            @update:model-value="val => (selectedAffiliate = val ? Number(val) : null)"
          >
            <option value="">선택 안 함</option>
            <option v-for="aff in filteredAffiliates" :value="aff.value" :key="aff.value">
              {{ aff.label }}
            </option>
          </CFormSelect>
          <div class="text-caption text-grey-darken-1">
            {{
              required
                ? '이 계정은 관계회사 선택이 필수입니다.'
                : '관계회사 정보를 선택하거나 변경할 수 있습니다.'
            }}
          </div>
        </div>
      </v-card-text>

      <v-card-actions class="px-4 pb-4">
        <v-spacer />
        <v-btn color="grey" variant="text" @click="handleCancel">취소</v-btn>
        <v-btn
          color="primary"
          variant="elevated"
          :disabled="required && !selectedAffiliate"
          @click="handleSelect"
        >
          확인
        </v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<style scoped>
.v-card-title {
  padding: 12px 16px;
}
</style>
