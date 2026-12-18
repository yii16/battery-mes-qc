<script setup>
import { onMounted, ref } from 'vue'
import { http } from './api/http'

// ================= 型号 =================
const models = ref([])
const modelsLoading = ref(false)
const modelsError = ref('')
const editingModel = ref(null)
const modelForm = ref(null)
const modelSubmitting = ref(false)
const modelActionMsg = ref('')
const modelActionError = ref('')

// ================= 规则 =================
const rules = ref([])
const rulesLoading = ref(false)
const rulesError = ref('')
const editingRule = ref(null)
const ruleForm = ref(null)
const ruleSubmitting = ref(false)
const ruleActionMsg = ref('')
const ruleActionError = ref('')
const ruleModelFilter = ref('')

// ================= 重新分选 =================
const sortingBatch = ref('BATCH-DEMO-001')
const sorting = ref(false)
const sortingResult = ref(null)
const sortingError = ref('')

function modelParams(m) {
  return `${m.nominal_capacity} Ah / ${m.nominal_voltage} V`
}
function modelCutoff(m) {
  return `${m.charge_cutoff_voltage} V / ${m.discharge_cutoff_volt} V`
}
function ruleRange(r) {
  return `${r.min_capacity} ~ ${r.max_capacity} Ah`
}
// 保留档位颜色
function gradeColor(grade) {
  return { A: '#10b981', B: '#3b82f6', C: '#f59e0b' }[grade] || '#6e6e73'
}

async function loadModels() {
  modelsLoading.value = true
  modelsError.value = ''
  try {
    const res = await http.get('/models', { params: { page: 1, page_size: 100 } })
    models.value = res.items || []
  } catch (error) {
    modelsError.value = error?.message || '型号加载失败'
  } finally {
    modelsLoading.value = false
  }
}

function startNewModel() {
  editingModel.value = 'new'
  modelForm.value = {
    model_id: '', model_name: '', nominal_capacity: 100, nominal_voltage: 3.2,
    charge_cutoff_voltage: 3.65, discharge_cutoff_volt: 2.5, max_acir_threshold: 0.5,
  }
  modelActionMsg.value = ''
  modelActionError.value = ''
}
function startEditModel(m) {
  editingModel.value = m.model_id
  modelForm.value = { ...m }
  modelActionMsg.value = ''
  modelActionError.value = ''
}
function cancelModelForm() {
  editingModel.value = null
  modelForm.value = null
}

async function saveModel() {
  modelSubmitting.value = true
  modelActionMsg.value = ''
  modelActionError.value = ''
  try {
    const body = {
      model_name: modelForm.value.model_name,
      nominal_capacity: Number(modelForm.value.nominal_capacity),
      nominal_voltage: Number(modelForm.value.nominal_voltage),
      charge_cutoff_voltage: Number(modelForm.value.charge_cutoff_voltage),
      discharge_cutoff_volt: Number(modelForm.value.discharge_cutoff_volt),
      max_acir_threshold: Number(modelForm.value.max_acir_threshold),
    }
    if (editingModel.value === 'new') {
      body.model_id = modelForm.value.model_id
      await http.post('/models', body)
      modelActionMsg.value = `型号 ${body.model_id} 创建成功`
    } else {
      await http.put(`/models/${editingModel.value}`, body)
      modelActionMsg.value = `型号 ${editingModel.value} 更新成功`
    }
    cancelModelForm()
    await loadModels()
  } catch (error) {
    modelActionError.value = error?.message || '保存失败'
  } finally {
    modelSubmitting.value = false
  }
}

async function deleteModel(m) {
  if (!window.confirm(`确认删除型号 ${m.model_id}？`)) return
  modelActionMsg.value = ''
  modelActionError.value = ''
  try {
    await http.delete(`/models/${m.model_id}`)
    modelActionMsg.value = `型号 ${m.model_id} 已删除`
    await loadModels()
  } catch (error) {
    modelActionError.value = error?.message || '删除失败'
  }
}

async function loadRules() {
  rulesLoading.value = true
  rulesError.value = ''
  try {
    const params = { page: 1, page_size: 100 }
    if (ruleModelFilter.value) params.model_id = ruleModelFilter.value
    const res = await http.get('/rules', { params })
    rules.value = res.items || []
  } catch (error) {
    rulesError.value = error?.message || '规则加载失败'
  } finally {
    rulesLoading.value = false
  }
}

function startNewRule() {
  editingRule.value = 'new'
  ruleForm.value = {
    rule_id: '', model_id: models.value[0]?.model_id || '', grade_name: 'A',
    min_capacity: 98, max_capacity: 103, max_acir: 0.3, max_k_value: 0.2,
    priority: 10, is_active: true,
  }
  ruleActionMsg.value = ''
  ruleActionError.value = ''
}
function startEditRule(r) {
  editingRule.value = r.rule_id
  ruleForm.value = { ...r, is_active: r.is_active ?? true }
  ruleActionMsg.value = ''
  ruleActionError.value = ''
}
function cancelRuleForm() {
  editingRule.value = null
  ruleForm.value = null
}

async function saveRule() {
  ruleSubmitting.value = true
  ruleActionMsg.value = ''
  ruleActionError.value = ''
  try {
    if (editingRule.value === 'new') {
      await http.post('/rules', {
        rule_id: ruleForm.value.rule_id,
        model_id: ruleForm.value.model_id,
        grade_name: ruleForm.value.grade_name,
        min_capacity: Number(ruleForm.value.min_capacity),
        max_capacity: Number(ruleForm.value.max_capacity),
        max_acir: Number(ruleForm.value.max_acir),
        max_k_value: Number(ruleForm.value.max_k_value),
        priority: Number(ruleForm.value.priority),
      })
      ruleActionMsg.value = `规则 ${ruleForm.value.rule_id} 创建成功`
    } else {
      await http.put(`/rules/${editingRule.value}`, {
        min_capacity: Number(ruleForm.value.min_capacity),
        max_capacity: Number(ruleForm.value.max_capacity),
        max_acir: Number(ruleForm.value.max_acir),
        max_k_value: Number(ruleForm.value.max_k_value),
        priority: Number(ruleForm.value.priority),
        is_active: !!ruleForm.value.is_active,
      })
      ruleActionMsg.value = `规则 ${editingRule.value} 更新成功`
    }
    cancelRuleForm()
    await loadRules()
  } catch (error) {
    ruleActionError.value = error?.message || '保存失败'
  } finally {
    ruleSubmitting.value = false
  }
}

async function deleteRule(r) {
  if (!window.confirm(`确认删除规则 ${r.rule_id}？`)) return
  ruleActionMsg.value = ''
  ruleActionError.value = ''
  try {
    await http.delete(`/rules/${r.rule_id}`)
    ruleActionMsg.value = `规则 ${r.rule_id} 已删除`
    await loadRules()
  } catch (error) {
    ruleActionError.value = error?.message || '删除失败'
  }
}

async function runSorting() {
  if (!window.confirm(`确认对批次 ${sortingBatch.value} 重新分选？将触发整批重排，约 16 秒。`)) return
  sorting.value = true
  sortingError.value = ''
  sortingResult.value = null
  try {
    sortingResult.value = await http.post(`/batches/${sortingBatch.value}/sorting`)
  } catch (error) {
    sortingError.value = error?.message || '重新分选失败'
  } finally {
    sorting.value = false
  }
}

onMounted(() => {
  loadModels()
  loadRules()
})
</script>

<template>
  <div class="rules-panel">
    <section class="card">
      <div class="card-head">
        <div>
          <h2>型号管理</h2>
          <p class="hint">电芯规格字典，规则与批次引用的基础</p>
        </div>
        <button class="btn primary small" @click="startNewModel">新建型号</button>
      </div>

      <p v-if="modelActionMsg" class="success-text">{{ modelActionMsg }}</p>
      <p v-if="modelActionError" class="error-text" role="alert">{{ modelActionError }}</p>

      <div v-if="editingModel" class="form-panel">
        <div class="form-title">{{ editingModel === 'new' ? '新建型号' : `编辑型号 ${editingModel}` }}</div>
        <div class="form-grid">
          <div class="field">
            <label>型号ID</label>
            <input v-model="modelForm.model_id" class="input" :disabled="editingModel !== 'new'" placeholder="MODEL-DEMO-100A" />
          </div>
          <div class="field">
            <label>型号名称</label>
            <input v-model="modelForm.model_name" class="input" placeholder="演示型号 100Ah" />
          </div>
          <div class="field">
            <label>标称容量 (Ah)</label>
            <input v-model.number="modelForm.nominal_capacity" type="number" step="0.1" class="input" />
          </div>
          <div class="field">
            <label>标称电压 (V)</label>
            <input v-model.number="modelForm.nominal_voltage" type="number" step="0.01" class="input" />
          </div>
          <div class="field">
            <label>充电截止电压 (V)</label>
            <input v-model.number="modelForm.charge_cutoff_voltage" type="number" step="0.01" class="input" />
          </div>
          <div class="field">
            <label>放电截止电压 (V)</label>
            <input v-model.number="modelForm.discharge_cutoff_volt" type="number" step="0.01" class="input" />
          </div>
          <div class="field">
            <label>ACIR 上限 (mΩ)</label>
            <input v-model.number="modelForm.max_acir_threshold" type="number" step="0.01" class="input" />
          </div>
        </div>
        <div class="form-actions">
          <button class="btn primary" :disabled="modelSubmitting" @click="saveModel">{{ modelSubmitting ? '保存中...' : '保存' }}</button>
          <button class="btn" @click="cancelModelForm">取消</button>
        </div>
      </div>

      <div v-if="modelsLoading" class="state-box" role="status">
        <div class="spinner"></div><span>加载型号中</span>
      </div>
      <div v-else-if="modelsError" class="state-box" role="alert">
        <p class="error-text">{{ modelsError }}</p>
        <button class="btn small" @click="loadModels">重试</button>
      </div>
      <div v-else-if="models.length === 0" class="empty-box">暂无型号</div>
      <div v-else class="table-wrap">
        <table>
          <thead>
            <tr>
              <th scope="col">型号ID</th>
              <th scope="col">名称</th>
              <th scope="col">标称参数</th>
              <th scope="col">截止电压（充 / 放）</th>
              <th scope="col" class="right">ACIR 上限</th>
              <th scope="col" class="right">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="m in models" :key="m.model_id">
              <td class="mono">{{ m.model_id }}</td>
              <td>{{ m.model_name }}</td>
              <td>{{ modelParams(m) }}</td>
              <td>{{ modelCutoff(m) }}</td>
              <td class="right">{{ m.max_acir_threshold }} mΩ</td>
              <td class="right">
                <div class="row-actions">
                  <button class="btn small" @click="startEditModel(m)">编辑</button>
                  <button class="btn small neutral" @click="deleteModel(m)">删除</button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <section class="card">
      <div class="card-head">
        <div>
          <h2>分选规则</h2>
          <p class="hint">同型号同档位只能有一条规则；未命中任何规则即判为报废</p>
        </div>
        <div class="inline">
          <select v-model="ruleModelFilter" class="select" @change="loadRules">
            <option value="">全部型号</option>
            <option v-for="m in models" :key="m.model_id" :value="m.model_id">{{ m.model_id }}</option>
          </select>
          <button class="btn primary small" @click="startNewRule">新建规则</button>
        </div>
      </div>

      <p v-if="ruleActionMsg" class="success-text">{{ ruleActionMsg }}</p>
      <p v-if="ruleActionError" class="error-text" role="alert">{{ ruleActionError }}</p>

      <div v-if="editingRule" class="form-panel">
        <div class="form-title">{{ editingRule === 'new' ? '新建规则' : `编辑规则 ${editingRule}` }}</div>
        <div class="form-grid">
          <div class="field">
            <label>规则ID</label>
            <input v-model="ruleForm.rule_id" class="input" :disabled="editingRule !== 'new'" placeholder="RULE-DEMO-A" />
          </div>
          <div class="field">
            <label>型号</label>
            <select v-model="ruleForm.model_id" class="input" :disabled="editingRule !== 'new'">
              <option v-for="m in models" :key="m.model_id" :value="m.model_id">{{ m.model_id }}</option>
            </select>
          </div>
          <div class="field">
            <label>档位</label>
            <select v-model="ruleForm.grade_name" class="input" :disabled="editingRule !== 'new'">
              <option value="A">A 档</option>
              <option value="B">B 档</option>
              <option value="C">C 档</option>
            </select>
          </div>
          <div class="field">
            <label>容量下限 (Ah)</label>
            <input v-model.number="ruleForm.min_capacity" type="number" step="0.1" class="input" />
          </div>
          <div class="field">
            <label>容量上限 (Ah)</label>
            <input v-model.number="ruleForm.max_capacity" type="number" step="0.1" class="input" />
          </div>
          <div class="field">
            <label>ACIR 上限 (mΩ)</label>
            <input v-model.number="ruleForm.max_acir" type="number" step="0.01" class="input" />
          </div>
          <div class="field">
            <label>K 值上限 (mV/h)</label>
            <input v-model.number="ruleForm.max_k_value" type="number" step="0.01" class="input" />
          </div>
          <div class="field">
            <label>优先级</label>
            <input v-model.number="ruleForm.priority" type="number" class="input" />
          </div>
          <div class="field" v-if="editingRule !== 'new'">
            <label>启用状态</label>
            <select v-model="ruleForm.is_active" class="input">
              <option :value="true">启用</option>
              <option :value="false">停用</option>
            </select>
          </div>
        </div>
        <div class="form-actions">
          <button class="btn primary" :disabled="ruleSubmitting" @click="saveRule">{{ ruleSubmitting ? '保存中...' : '保存' }}</button>
          <button class="btn" @click="cancelRuleForm">取消</button>
        </div>
      </div>

      <div v-if="rulesLoading" class="state-box" role="status">
        <div class="spinner"></div><span>加载规则中</span>
      </div>
      <div v-else-if="rulesError" class="state-box" role="alert">
        <p class="error-text">{{ rulesError }}</p>
        <button class="btn small" @click="loadRules">重试</button>
      </div>
      <div v-else-if="rules.length === 0" class="empty-box">暂无规则</div>
      <div v-else class="rule-list">
        <div v-for="r in rules" :key="r.rule_id" class="rule-card">
          <div class="rule-main">
            <div class="rule-head">
              <span class="grade-chip" :style="{ color: gradeColor(r.grade_name), borderColor: gradeColor(r.grade_name) }">{{ r.grade_name }} 档</span>
              <span class="mono rule-id">{{ r.rule_id }}</span>
              <span class="muted">{{ r.model_id }}</span>
              <span v-if="!r.is_active" class="tag">已停用</span>
            </div>
            <div class="rule-meta">
              <span>容量 <strong>{{ ruleRange(r) }}</strong></span>
              <span>ACIR ≤ <strong>{{ r.max_acir }} mΩ</strong></span>
              <span>K ≤ <strong>{{ r.max_k_value }} mV/h</strong></span>
              <span>优先级 <strong>{{ r.priority }}</strong></span>
            </div>
          </div>
          <div class="rule-actions">
            <button class="btn small" @click="startEditRule(r)">编辑</button>
            <button class="btn small neutral" @click="deleteRule(r)">删除</button>
          </div>
        </div>
      </div>
    </section>

    <section class="card">
      <div class="card-head">
        <div>
          <h2>批次重新分选</h2>
          <p class="hint">仅对演示批次操作；触发整批重排约 16 秒，请谨慎使用</p>
        </div>
      </div>
      <div class="inline">
        <input v-model="sortingBatch" class="input" placeholder="批次号" style="width: 220px" />
        <button class="btn primary" :disabled="sorting" @click="runSorting">{{ sorting ? '分选中...' : '开始分选' }}</button>
      </div>
      <p v-if="sortingError" class="error-text" style="margin-top: 12px" role="alert">{{ sortingError }}</p>
      <div v-if="sortingResult" class="sorting-result">
        <p class="success-text">分选完成：重排 {{ sortingResult.resorted_rows }} 行</p>
        <div class="sorting-grades">
          <div v-for="g in sortingResult.grades || []" :key="g.grade" class="sorting-grade">
            <span class="grade-chip" :style="{ color: gradeColor(g.grade), borderColor: gradeColor(g.grade) }">{{ g.grade }}</span>
            <strong>{{ g.cnt }}</strong>
            <span class="muted">({{ g.pct }}%)</span>
          </div>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.rules-panel {
  display: flex;
  flex-direction: column;
  gap: 24px;
  color: #1d1d1f;
  font-size: 14px;
  line-height: 1.6;
}
.card {
  background: #ffffff;
  border: 1px solid rgba(0, 0, 0, 0.06);
  border-radius: 18px;
  padding: 24px;
  transition: transform 0.25s ease, box-shadow 0.25s ease;
}
.card:hover {
  transform: translateY(-2px);
  box-shadow: 0 12px 30px rgba(0, 0, 0, 0.05);
}
.card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 18px;
}
.card-head h2 { margin: 0; font-size: 19px; font-weight: 600; letter-spacing: -0.01em; }
.hint { margin: 6px 0 0; color: #6e6e73; font-size: 13px; }

.inline { display: flex; align-items: center; gap: 10px; }

.btn {
  height: 34px;
  padding: 0 16px;
  border: 1px solid #d2d2d7;
  border-radius: 999px;
  background: #ffffff;
  color: #1d1d1f;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: all .2s;
  white-space: nowrap;
}
.btn:hover:not(:disabled) { background: #f5f5f7; }
.btn:disabled { opacity: .45; cursor: not-allowed; }
.btn.primary { background: #1d1d1f; border-color: #1d1d1f; color: #fff; font-weight: 600; }
.btn.primary:hover:not(:disabled) { background: #333336; }
.btn.small { height: 30px; padding: 0 12px; font-size: 12px; }
/* 删除按钮：中性，无彩色 */
.btn.neutral { color: #6e6e73; border-color: #d2d2d7; }
.btn.neutral:hover:not(:disabled) { background: #f5f5f7; color: #1d1d1f; }

.input, .select {
  height: 36px;
  padding: 0 12px;
  border: 1px solid #d2d2d7;
  border-radius: 10px;
  background: #fff;
  color: #1d1d1f;
  font-size: 13px;
  outline: none;
  transition: border-color .2s, box-shadow .2s;
}
.input:focus, .select:focus {
  border-color: #1d1d1f;
  box-shadow: 0 0 0 3px rgba(29, 29, 31, 0.12);
}
.input:disabled, .select:disabled { opacity: .7; cursor: not-allowed; }

.success-text { color: #10b981; margin: 0 0 12px; font-size: 13px; }
.error-text { color: #dc2626; margin: 0 0 12px; font-size: 13px; }
.muted { color: #6e6e73; font-size: 13px; }
.mono { font-family: Consolas, monospace; }

.form-panel {
  background: #f9f9fb;
  border: 1px solid #e5e5ea;
  border-radius: 14px;
  padding: 20px 22px;
  margin-bottom: 20px;
}
.form-title { font-size: 14px; font-weight: 600; color: #1d1d1f; margin-bottom: 16px; }
.form-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px 16px; }
.field { display: flex; flex-direction: column; gap: 6px; min-width: 0; }
.field label { font-size: 12px; color: #6e6e73; }
.form-actions { display: flex; gap: 10px; margin-top: 18px; }

.state-box {
  display: flex; flex-direction: column; align-items: center; justify-content: center;
  gap: 12px; min-height: 140px; color: #6e6e73; font-size: 13px;
}
.empty-box { text-align: center; color: #6e6e73; font-size: 13px; padding: 36px 0; }
.spinner {
  width: 22px; height: 22px;
  border: 2px solid #e5e5ea;
  border-top-color: #1d1d1f;
  border-radius: 50%;
  animation: spin .8s linear infinite;
}
@keyframes spin { to { transform: rotate(360deg); } }

.table-wrap { overflow-x: auto; border: 1px solid #e5e5ea; border-radius: 12px; }
table { width: 100%; border-collapse: separate; border-spacing: 0; font-size: 13.5px; }
th {
  padding: 14px 18px;
  background: #f9f9fb;
  color: #6e6e73;
  font-weight: 500;
  font-size: 12px;
  text-align: left;
  border-bottom: 1px solid #e5e5ea;
  white-space: nowrap;
}
td {
  padding: 16px 18px;
  border-bottom: 1px solid #f0f0f2;
  color: #1d1d1f;
  white-space: nowrap;
}
tbody tr:last-child td { border-bottom: none; }
tbody tr:hover td { background: #fbfbfd; }
th.right, td.right { text-align: right; }
.row-actions { display: inline-flex; gap: 6px; justify-content: flex-end; }

.rule-list { display: flex; flex-direction: column; gap: 12px; }
.rule-card {
  display: flex; align-items: center; justify-content: space-between; gap: 20px;
  padding: 16px 20px;
  background: #f9f9fb;
  border: 1px solid #e5e5ea;
  border-radius: 14px;
  transition: border-color .15s, background .15s;
}
.rule-card:hover { border-color: #d2d2d7; background: #ffffff; }
.rule-main { display: flex; flex-direction: column; gap: 8px; min-width: 0; }
.rule-head { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.rule-id { font-size: 14px; font-weight: 600; color: #1d1d1f; }
.rule-meta { display: flex; flex-wrap: wrap; gap: 6px 22px; color: #6e6e73; font-size: 13px; }
.rule-meta strong { color: #1d1d1f; font-weight: 500; font-variant-numeric: tabular-nums; }
.rule-actions { display: flex; gap: 8px; flex-shrink: 0; }

.grade-chip {
  display: inline-flex; align-items: center; justify-content: center;
  padding: 2px 10px;
  border: 1px solid #d2d2d7;
  border-radius: 999px;
  font-size: 12px; font-weight: 600; line-height: 1.5; white-space: nowrap;
  background: #ffffff;
}
.tag {
  display: inline-block; padding: 2px 10px;
  border: 1px solid #d2d2d7; border-radius: 999px;
  color: #6e6e73; font-size: 12px; line-height: 1.5; white-space: nowrap;
  background: #ffffff;
}

.sorting-result { margin-top: 16px; }
.sorting-grades { display: flex; flex-wrap: wrap; gap: 20px; margin-top: 12px; }
.sorting-grade { display: flex; align-items: baseline; gap: 8px; }
.sorting-grade strong { font-size: 20px; color: #1d1d1f; font-variant-numeric: tabular-nums; }

@media (max-width: 960px) {
  .card-head { flex-direction: column; align-items: flex-start; }
  .form-grid { grid-template-columns: 1fr 1fr; }
  .rule-card { flex-direction: column; align-items: flex-start; }
  .rule-actions { align-self: flex-end; }
}
</style>