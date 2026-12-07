<template>
  <section class="page" :data-module="meta.key">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }}</h2>
        <p class="page-desc">{{ meta.desc }}</p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="open-create" type="button" @click="openCreate">
          登记{{ meta.entity }}
        </button>
        <button class="btn" data-testid="export" type="button" @click="exportRows">
          导出{{ meta.name }}清单
        </button>
      </div>
    </header>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <p class="status-legend">
      <span v-for="item in statusSummary" :key="item.status" class="legend-item">
        {{ item.status }}：{{ item.count }}
      </span>
    </p>

    <form class="filter-bar" @submit.prevent="reload">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

    <div class="table-scroll"><table class="data-table">
      <thead>
        <tr>
          <th v-for="column in meta.fields" :key="column">{{ column }}</th>
          <th>当前状态</th>
          <th>可执行动作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="String(row.id)" :data-testid="`row-${row.id}`" :data-status="String(row.status)">
          <td v-for="column in meta.fields" :key="column">{{ row[column] ?? '—' }}</td>
          <td>{{ row.status }}</td>
          <td class="row-actions">
            <button
              v-for="action in meta.actions"
              :key="action"
              class="link"
              type="button"
              :data-testid="`action-${row.id}-${action}`"
              @click="runAction(action, row)"
            >
              {{ action }}
            </button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="meta.fields.length + 2" class="empty-state">
            暂无{{ meta.name }}数据，可先登记{{ meta.entity }}
          </td>
        </tr>
      </tbody>
    </table></div>

    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <label v-for="field in meta.fields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" :required="meta.fields.slice(0, 3).includes(field)" />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <div v-if="showActionModal" class="modal-backdrop" data-testid="action-modal">
      <form class="modal" @submit.prevent="submitAction">
        <h3>{{ actionSchema?.title ?? pendingAction?.action }}</h3>
        <p class="modal-tip">办理对象：{{ meta.name }} #{{ pendingAction?.rowId }}（{{ pendingAction?.rowName }}）</p>
        <label v-for="field in actionSchema?.fields ?? []" :key="field.key" class="create-field">
          <span>{{ field.label }}<em v-if="field.required"> *</em></span>
          <select
            v-if="field.options"
            v-model="actionValues[field.key]"
            :data-testid="`action-field-${field.key}`"
            :required="field.required"
          >
            <option value="" disabled>请选择{{ field.label }}</option>
            <option v-for="option in field.options" :key="option" :value="option">{{ option }}</option>
          </select>
          <input
            v-else
            v-model="actionValues[field.key]"
            :data-testid="`action-field-${field.key}`"
            :placeholder="field.placeholder ?? ''"
            :required="field.required"
          />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showActionModal = false">取消</button>
          <button class="btn primary" data-testid="submit-action" type="submit" :disabled="actionRunning">
            {{ actionRunning ? '提交中…' : '确认办理' }}
          </button>
        </div>
      </form>
    </div>

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="successMessage" class="success-text" data-testid="action-success">{{ successMessage }}</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  createEntry,
  downloadEntries,
  listEntries,
  moduleMeta,
  runAction as applyAction,
} from '@/api/backend-service'
import { actionFormSchema, type ActionFormSchema } from '@/data/action-forms'
import type { EntryRow } from '@/data/types'

const props = defineProps<{ moduleKey: string }>()
const meta = moduleMeta(props.moduleKey)
const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const successMessage = ref('')
const filters = ref<Record<string, string>>({})
const filterFields = meta.fields.slice(0, 3)
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})
const showActionModal = ref(false)
const actionRunning = ref(false)
const pendingAction = ref<{ action: string; rowId: number; rowName: string } | null>(null)
const actionValues = ref<Record<string, string>>({})
const actionSchema = computed<ActionFormSchema | undefined>(() =>
  pendingAction.value ? actionFormSchema(pendingAction.value.action) : undefined,
)
const stats = computed(() => [
  { label: meta.metrics[0], value: total.value },
  {
    label: meta.metrics[1],
    value: rows.value.filter((row) => row.status === (meta.statStatuses?.[0] ?? meta.statuses[1])).length,
  },
  {
    label: meta.metrics[2],
    value: rows.value.filter((row) => row.status === (meta.statStatuses?.[1]
      ?? (meta.statuses.includes('已确认') ? '已确认' : meta.statuses[meta.statuses.length - 1]))).length,
  },
])
const statusSummary = computed(() =>
  meta.statuses.map((status) => ({
    status,
    count: rows.value.filter((row) => String(row.status) === status).length,
  })),
)

function resetFilters() {
  filters.value = {}
  void reload()
}

async function exportRows() {
  errorMessage.value = ''
  try {
    await downloadEntries(meta.key, filters.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '导出失败'
  }
}

function openCreate() {
  createValues.value = Object.fromEntries(meta.fields.map((field) => [field, '']))
  errorMessage.value = ''
  showCreate.value = true
}

async function submitCreate() {
  creating.value = true
  errorMessage.value = ''
  try {
    const result = await createEntry(meta.key, createValues.value)
    if (!result.ok) throw new Error(result.message)
    showCreate.value = false
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '登记失败'
  } finally {
    creating.value = false
  }
}

async function runAction(action: string, row: EntryRow) {
  errorMessage.value = ''
  successMessage.value = ''
  const schema = actionFormSchema(action)
  if (schema) {
    pendingAction.value = {
      action,
      rowId: Number(row.id),
      rowName: String(row[meta.fields[0]] ?? row.id),
    }
    actionValues.value = Object.fromEntries(schema.fields.map((field) => [field.key, '']))
    showActionModal.value = true
    return
  }
  await dispatchAction(action, Number(row.id), {})
}

async function submitAction() {
  if (!pendingAction.value) return
  actionRunning.value = true
  errorMessage.value = ''
  try {
    const values = Object.fromEntries(
      Object.entries(actionValues.value).filter(([, value]) => value.trim() !== ''),
    )
    await dispatchAction(pendingAction.value.action, pendingAction.value.rowId, values)
    showActionModal.value = false
  } finally {
    actionRunning.value = false
  }
}

async function dispatchAction(action: string, rowId: number, values: Record<string, string>) {
  try {
    const result = await applyAction(meta.key, rowId, action, values)
    if (!result.ok) throw new Error(result.message)
    successMessage.value = result.message
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  }
}

let requestNumber = 0
async function reload() {
  const current = ++requestNumber
  errorMessage.value = ''
  try {
    const payload = await listEntries(meta.key, filters.value)
    if (current !== requestNumber) return
    rows.value = payload.items
    total.value = payload.total
  } catch (error) {
    if (current === requestNumber) errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
  }
}

onMounted(reload)
</script>
