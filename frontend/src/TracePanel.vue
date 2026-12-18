<script setup>
import { onBeforeUnmount, ref, nextTick } from 'vue'
import { http } from './api/http'

const cellCode = ref('')
const loading = ref(false)
const errorMsg = ref('')
const traceData = ref(null)

const curves = ref([])
const curvesLoading = ref(false)
const curvesError = ref('')

const selectedCurve = ref(null)
const curveDetail = ref(null)
const curveDetailLoading = ref(false)
const curveDetailError = ref('')
const curveAnalysis = ref(null)

const chartRef = ref(null)
let chart = null
let resizeObserver = null

const lifecycleSteps = ['INIT', 'FORMATION', 'AGING', 'GRADING', 'INSPECTED', 'SORTED']

// 检测录入（演示，谨慎使用）
const showInspectionForm = ref(false)
const inspectionSubmitting = ref(false)
const inspectionMsg = ref('')
const inspectionError = ref('')
const inspectionForm = ref({
  cell_code: '',
  actual_capacity: 268.5,
  ocv1_voltage: 3.30,
  ocv2_voltage: 3.2964,
  acir_value: 0.16,
  calculated_k_val: 0.15,
})

async function searchTrace() {
  const code = cellCode.value.trim()
  if (!code) return
  loading.value = true
  errorMsg.value = ''
  traceData.value = null
  curves.value = []
  curveDetail.value = null
  curveAnalysis.value = null
  selectedCurve.value = null
  if (chart) { chart.dispose(); chart = null }

  try {
    const data = await http.get(`/cells/${encodeURIComponent(code)}/trace`)
    traceData.value = data
  } catch (error) {
    errorMsg.value = error?.message || '查询失败'
    loading.value = false
    return
  }

  loading.value = false
  await loadCurves(code)
}

async function searchByCode(code) {
  if (!code) return
  cellCode.value = code
  await searchTrace()
}

async function loadCurves(code) {
  curvesLoading.value = true
  curvesError.value = ''
  try {
    const data = await http.get(`/cells/${encodeURIComponent(code)}/curves`)
    curves.value = data.curves || []
  } catch (error) {
    curvesError.value = error?.message || '曲线加载失败'
  } finally {
    curvesLoading.value = false
  }
}

async function selectCurve(curve) {
  selectedCurve.value = curve
  curveDetailLoading.value = true
  curveDetailError.value = ''
  curveDetail.value = null
  curveAnalysis.value = null
  if (chart) { chart.dispose(); chart = null }

  try {
    const [detail, analysis] = await Promise.all([
      http.get(`/curves/${curve.id}`, { params: { max_points: 2000 } }),
      http.get(`/curves/${curve.id}/analysis`).catch(() => null),
    ])
    curveDetail.value = detail
    curveAnalysis.value = analysis
  } catch (error) {
    curveDetailError.value = error?.message || '曲线详情加载失败'
  } finally {
    curveDetailLoading.value = false
  }

  await nextTick()
  setTimeout(() => renderCurveChart(), 120)
}

async function renderCurveChart() {
  if (!chartRef.value || !curveDetail.value) return

  const [core, charts, components, renderers] = await Promise.all([
    import('echarts/core'),
    import('echarts/charts'),
    import('echarts/components'),
    import('echarts/renderers'),
  ])

  core.use([
    charts.LineChart,
    components.TooltipComponent,
    components.LegendComponent,
    components.GridComponent,
    components.DataZoomComponent,
    renderers.CanvasRenderer,
  ])

  if (chart) chart.dispose()
  chart = core.init(chartRef.value)

  const points = curveDetail.value.points || []

  chart.setOption({
    tooltip: {
      trigger: 'axis',
      backgroundColor: '#ffffff',
      borderColor: '#e5e5ea',
      textStyle: { color: '#1d1d1f', fontSize: 12 },
    },
    legend: { bottom: 0, textStyle: { color: '#6e6e73', fontSize: 12 } },
    grid: { top: 32, left: 56, right: 56, bottom: 64 },
    xAxis: {
      type: 'category',
      data: points.map(p => p.elapsed_s),
      axisLine: { lineStyle: { color: '#d2d2d7' } },
      axisLabel: { color: '#6e6e73', fontSize: 11 },
    },
    yAxis: [
      {
        type: 'value', name: 'V',
        nameTextStyle: { color: '#6e6e73', fontSize: 11 },
        axisLine: { lineStyle: { color: '#d2d2d7' } },
        axisLabel: { color: '#6e6e73', fontSize: 11 },
        splitLine: { lineStyle: { color: '#e5e5ea' } },
      },
      {
        type: 'value', name: 'A / ℃',
        nameTextStyle: { color: '#6e6e73', fontSize: 11 },
        axisLine: { lineStyle: { color: '#d2d2d7' } },
        axisLabel: { color: '#6e6e73', fontSize: 11 },
        splitLine: { show: false },
      },
    ],
    dataZoom: [
      { type: 'inside', start: 0, end: 100 },
      { type: 'slider', start: 0, end: 100, bottom: 36, textStyle: { color: '#6e6e73' } },
    ],
    series: [
      { name: '电压 (V)', type: 'line', data: points.map(p => p.voltage_v), symbol: 'none', lineStyle: { color: '#10b981', width: 2 } },
      { name: '电流 (A)', type: 'line', yAxisIndex: 1, data: points.map(p => p.current_a), symbol: 'none', lineStyle: { color: '#f59e0b', width: 2 } },
      { name: '温度 (℃)', type: 'line', yAxisIndex: 1, data: points.map(p => p.temperature_c), symbol: 'none', lineStyle: { color: '#3b82f6', width: 2 } },
    ],
  })

  if (typeof ResizeObserver !== 'undefined' && !resizeObserver && chartRef.value) {
    resizeObserver = new ResizeObserver(() => chart?.resize())
    resizeObserver.observe(chartRef.value)
  }
}

function openInspectionForm() {
  inspectionForm.value.cell_code = traceData.value?.cell?.cell_code || cellCode.value.trim()
  inspectionMsg.value = ''
  inspectionError.value = ''
  showInspectionForm.value = true
}

async function submitInspection() {
  if (!window.confirm('确认提交检测录入？该操作会写入质量检测结果，请仅对演示电芯使用。')) return
  inspectionSubmitting.value = true
  inspectionMsg.value = ''
  inspectionError.value = ''
  try {
    const body = {
      cell_code: inspectionForm.value.cell_code.trim(),
      actual_capacity: Number(inspectionForm.value.actual_capacity),
      ocv1_voltage: Number(inspectionForm.value.ocv1_voltage),
      ocv2_voltage: Number(inspectionForm.value.ocv2_voltage),
      acir_value: Number(inspectionForm.value.acir_value),
      calculated_k_val: Number(inspectionForm.value.calculated_k_val),
    }
    const res = await http.post('/inspections', body)
    const grade = res?.result?.allocated_grade || res?.allocated_grade || ''
    inspectionMsg.value = `录入成功${grade ? '，自动定档：' + grade : ''}`
    if (body.cell_code === cellCode.value.trim()) await searchTrace()
  } catch (error) {
    inspectionError.value = error?.message || '检测录入失败'
  } finally {
    inspectionSubmitting.value = false
  }
}

defineExpose({ searchByCode })

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  chart?.dispose()
  chart = null
})
</script>

<template>
  <div class="trace-panel">
    <div class="card search-card">
      <div class="inline">
        <input
          v-model="cellCode"
          class="input"
          placeholder="输入电芯条码，例如 FC-BATCH-DEMO-001-099958"
          style="width: 420px"
          @keyup.enter="searchTrace"
        />
        <button class="btn primary" :disabled="loading" @click="searchTrace">
          {{ loading ? '查询中...' : '查询' }}
        </button>
      </div>
      <div class="sample-hint">
        <span class="muted">样例：</span>
        <button class="link-btn" @click="searchByCode('FC-BATCH-DEMO-001-099958')">FC-BATCH-DEMO-001-099958</button>
        <button class="link-btn" @click="searchByCode('FC-BATCH-DEMO-001-037238')">FC-BATCH-DEMO-001-037238</button>
        <button class="link-btn" @click="searchByCode('FC-BATCH-DEMO-001-000001')">FC-BATCH-DEMO-001-000001</button>
      </div>
    </div>

    <div v-if="errorMsg" class="card" style="text-align:center; padding: 40px" role="alert">
      <p class="error-text">{{ errorMsg }}</p>
    </div>

    <template v-if="traceData">
      <div class="card">
        <div class="card-head"><h2>电芯基本信息</h2></div>
        <div class="info-grid">
          <div class="info-item"><span class="muted">电芯条码</span><strong class="mono">{{ traceData.cell?.cell_code }}</strong></div>
          <div class="info-item"><span class="muted">批次</span><strong>{{ traceData.cell?.batch_no }}</strong></div>
          <div class="info-item"><span class="muted">型号</span><strong>{{ traceData.cell?.model_id }}</strong></div>
          <div class="info-item"><span class="muted">工单</span><strong>{{ traceData.cell?.order_no }}</strong></div>
          <div class="info-item"><span class="muted">当前阶段</span><span class="tag">{{ traceData.cell?.current_step }}</span></div>
        </div>

        <div class="lifecycle" role="status" aria-label="电芯生命周期">
          <div
            v-for="(step, index) in lifecycleSteps"
            :key="step"
            :class="['step', {
              done: lifecycleSteps.indexOf(traceData.cell?.current_step) >= index,
              current: traceData.cell?.current_step === step,
            }]"
          >
            <span class="step-index">{{ index + 1 }}</span>
            <span class="step-name">{{ step }}</span>
          </div>
        </div>
      </div>

      <div class="card">
        <div class="card-head">
          <h2>检测历史</h2>
          <span class="muted">{{ (traceData.inspections || []).length }} 条</span>
        </div>
        <div v-if="(traceData.inspections || []).length === 0" class="empty-cell">暂无检测记录</div>
        <div v-else class="table-wrap">
          <table>
            <thead>
              <tr>
                <th scope="col">次数</th>
                <th scope="col" class="right">容量(Ah)</th>
                <th scope="col" class="right">OCV1</th>
                <th scope="col" class="right">OCV2</th>
                <th scope="col" class="right">ACIR(mΩ)</th>
                <th scope="col" class="right">K(mV/h)</th>
                <th scope="col">档位</th>
                <th scope="col">合格</th>
                <th scope="col">处置</th>
                <th scope="col">最终</th>
                <th scope="col">时间</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(ins, idx) in traceData.inspections" :key="ins.result_id || idx">
                <td>{{ ins.inspection_no }}</td>
                <td class="right">{{ ins.actual_capacity }}</td>
                <td class="right">{{ ins.ocv1_voltage }}</td>
                <td class="right">{{ ins.ocv2_voltage }}</td>
                <td class="right">{{ ins.acir_value }}</td>
                <td class="right">{{ ins.calculated_k_val }}</td>
                <td><span class="tag">{{ ins.allocated_grade }}</span></td>
                <td>{{ ins.is_qualified ? '是' : '否' }}</td>
                <td>{{ ins.disposal_action }}</td>
                <td>{{ ins.is_final ? '✓' : '—' }}</td>
                <td>{{ ins.inspected_time }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <div class="card-head">
          <h2>上架绑定记录</h2>
          <span class="muted">{{ (traceData.binds || []).length }} 条</span>
        </div>
        <div v-if="(traceData.binds || []).length === 0" class="empty-cell">暂无绑定记录</div>
        <div v-else class="table-wrap">
          <table>
            <thead>
              <tr>
                <th scope="col">工序</th>
                <th scope="col">绑定ID</th>
                <th scope="col">通道</th>
                <th scope="col">开始时间</th>
                <th scope="col">结束时间</th>
                <th scope="col">曲线引用</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(bind, idx) in traceData.binds" :key="bind.bind_id || idx">
                <td>{{ bind.process_type }}</td>
                <td class="mono">{{ bind.bind_id }}</td>
                <td>{{ bind.channel_id || '—' }}</td>
                <td>{{ bind.start_time || '—' }}</td>
                <td>{{ bind.end_time || '—' }}</td>
                <td>{{ (bind.curve_refs || []).length }} 条</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <div class="card-head"><h2>充放电曲线</h2></div>
        <div v-if="curvesLoading" class="center-state small" role="status">
          <div class="spinner"></div><p>正在加载曲线列表</p>
        </div>
        <div v-else-if="curvesError" class="center-state small" role="alert">
          <p class="error-text">{{ curvesError }}</p>
        </div>
        <div v-else-if="curves.length === 0" class="empty-cell" style="padding: 48px">
          该电芯暂无曲线数据
        </div>
        <template v-else>
          <div class="curve-list">
            <button
              v-for="curve in curves"
              :key="curve.id"
              :class="['curve-item', { active: selectedCurve?.id === curve.id }]"
              @click="selectCurve(curve)"
            >
              <span class="curve-process">{{ curve.process_type }}</span>
              <span class="curve-step">Step {{ curve.step_no }}</span>
              <span class="muted">{{ curve.point_count }} 点</span>
            </button>
          </div>
          <div v-if="curveDetailLoading" class="center-state small" role="status">
            <div class="spinner"></div><p>正在加载曲线详情</p>
          </div>
          <div v-else-if="curveDetailError" class="center-state small" role="alert">
            <p class="error-text">{{ curveDetailError }}</p>
          </div>
          <div v-else-if="curveDetail" class="curve-detail">
            <div class="curve-meta">
              <span class="tag">{{ curveDetail.process_type }} · Step {{ curveDetail.step_no }}</span>
              <span v-if="curveDetail.downsampled" class="muted">
                已抽稀（原始 {{ curveDetail.original_point_count }} 点）
              </span>
              <span class="muted">{{ curveDetail.point_count }} 点</span>
            </div>

            <div v-if="curveAnalysis?.analysis?.integral" class="integral-row">
              <span>积分容量：</span>
              <span>充电 {{ curveAnalysis.analysis.integral.charge_ah }} Ah</span>
              <span>放电 {{ curveAnalysis.analysis.integral.discharge_ah }} Ah</span>
              <span>净 {{ curveAnalysis.analysis.integral.net_ah }} Ah</span>
            </div>

            <div ref="chartRef" class="curve-chart"></div>
          </div>
        </template>
      </div>

      <div class="card">
        <div class="card-head">
          <h2>检测录入（演示）</h2>
          <button class="btn small" @click="openInspectionForm">
            {{ showInspectionForm ? '收起' : '打开表单' }}
          </button>
        </div>
        <p class="muted">仅对演示电芯使用，可能改动质量基线；提交后自动定档。</p>
        <p v-if="inspectionMsg" class="success-text">{{ inspectionMsg }}</p>
        <p v-if="inspectionError" class="error-text" role="alert">{{ inspectionError }}</p>

        <div v-if="showInspectionForm" class="form-panel">
          <div class="form-grid">
            <div class="field">
              <label>电芯条码</label>
              <input v-model="inspectionForm.cell_code" class="input" />
            </div>
            <div class="field">
              <label>容量 (Ah)</label>
              <input v-model.number="inspectionForm.actual_capacity" type="number" step="0.1" class="input" />
            </div>
            <div class="field">
              <label>OCV1 (V)</label>
              <input v-model.number="inspectionForm.ocv1_voltage" type="number" step="0.01" class="input" />
            </div>
            <div class="field">
              <label>OCV2 (V)</label>
              <input v-model.number="inspectionForm.ocv2_voltage" type="number" step="0.01" class="input" />
            </div>
            <div class="field">
              <label>ACIR (mΩ)</label>
              <input v-model.number="inspectionForm.acir_value" type="number" step="0.01" class="input" />
            </div>
            <div class="field">
              <label>K 值 (mV/h)</label>
              <input v-model.number="inspectionForm.calculated_k_val" type="number" step="0.01" class="input" />
            </div>
          </div>
          <div class="form-actions">
            <button class="btn primary" :disabled="inspectionSubmitting" @click="submitInspection">
              {{ inspectionSubmitting ? '提交中...' : '提交检测录入' }}
            </button>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.trace-panel {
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
.search-card { padding: 20px 24px; }
.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 16px;
}
.card-head h2 { margin: 0; font-size: 19px; font-weight: 600; letter-spacing: -0.01em; }

.inline { display: flex; align-items: center; gap: 10px; }
.input {
  height: 36px;
  padding: 0 12px;
  border: 1px solid #d2d2d7;
  border-radius: 10px;
  background: #fff;
  color: #1d1d1f;
  font-size: 13px;
  outline: none;
}
.input:focus { border-color: #1d1d1f; box-shadow: 0 0 0 3px rgba(29,29,31,0.12); }
.btn {
  height: 36px;
  padding: 0 18px;
  border: 1px solid #d2d2d7;
  border-radius: 999px;
  background: #fff;
  color: #1d1d1f;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: all .2s;
}
.btn:hover:not(:disabled) { background: #f5f5f7; }
.btn:disabled { opacity: .45; cursor: not-allowed; }
.btn.primary { background: #1d1d1f; border-color: #1d1d1f; color: #fff; font-weight: 600; }
.btn.primary:hover:not(:disabled) { background: #333336; }
.btn.small { height: 30px; padding: 0 12px; font-size: 12px; }

.sample-hint {
  margin-top: 14px;
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
  font-size: 12px;
}
.link-btn {
  border: none;
  background: transparent;
  color: #1d1d1f;
  cursor: pointer;
  font-size: 12px;
  padding: 0;
}
.link-btn:hover { text-decoration: underline; }

.info-grid {
  display: grid;
  grid-template-columns: repeat(5, 1fr);
  gap: 20px;
  margin-bottom: 28px;
}
.info-item { display: flex; flex-direction: column; gap: 8px; }
.info-item strong { color: #1d1d1f; font-size: 14px; font-weight: 500; }

.lifecycle {
  display: flex;
  align-items: stretch;
  gap: 6px;
  padding: 22px 0 4px;
  border-top: 1px solid #e5e5ea;
}
.step {
  flex: 1;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 14px;
  border-radius: 10px;
  background: #f5f5f7;
  color: #6e6e73;
  transition: all .2s;
}
.step.done { background: rgba(16, 185, 129, 0.1); color: #10b981; }
.step.current {
  background: rgba(16, 185, 129, 0.16);
  color: #10b981;
  box-shadow: inset 0 0 0 1px #10b981;
  font-weight: 600;
}
.step-index {
  width: 24px; height: 24px;
  border-radius: 50%;
  background: #e5e5ea;
  color: #6e6e73;
  display: flex; align-items: center; justify-content: center;
  font-size: 12px; flex-shrink: 0;
}
.step.done .step-index, .step.current .step-index {
  background: #10b981;
  color: #ffffff;
}
.step-name { font-size: 12px; }

.table-wrap { overflow-x: auto; border: 1px solid #e5e5ea; border-radius: 12px; }
table { width: 100%; border-collapse: separate; border-spacing: 0; font-size: 13.5px; }
th {
  padding: 14px 16px;
  background: #f9f9fb;
  color: #6e6e73;
  font-weight: 500;
  font-size: 12px;
  text-align: left;
  border-bottom: 1px solid #e5e5ea;
  white-space: nowrap;
}
td {
  padding: 15px 16px;
  border-bottom: 1px solid #f0f0f2;
  color: #1d1d1f;
  white-space: nowrap;
}
tbody tr:last-child td { border-bottom: none; }
tbody tr:hover td { background: #fbfbfd; }
.right { text-align: right; }
.mono { font-family: Consolas, monospace; }
.muted { color: #6e6e73; font-size: 13px; }

.tag {
  display: inline-block;
  padding: 2px 10px;
  border: 1px solid #d2d2d7;
  border-radius: 999px;
  color: #1d1d1f;
  font-size: 12px;
  line-height: 1.5;
  white-space: nowrap;
  background: #fff;
}

.curve-list { display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 24px; }
.curve-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 16px;
  border: 1px solid #e5e5ea;
  border-radius: 10px;
  background: #ffffff;
  color: #1d1d1f;
  font-size: 12.5px;
  cursor: pointer;
  transition: all .15s;
}
.curve-item:hover { border-color: #1d1d1f; }
.curve-item.active { border-color: #1d1d1f; background: #f5f5f7; color: #1d1d1f; font-weight: 600; }
.curve-process { font-weight: 600; }
.curve-step { font-family: Consolas, monospace; }

.curve-detail { border-top: 1px solid #e5e5ea; padding-top: 20px; }
.curve-meta { display: flex; align-items: center; gap: 14px; margin-bottom: 16px; flex-wrap: wrap; }
.integral-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 18px;
  margin: -8px 0 16px;
  font-size: 13px;
  color: #6e6e73;
  font-variant-numeric: tabular-nums;
}
.curve-chart { width: 100%; height: 420px; }

.empty-cell { text-align: center; color: #6e6e73; padding: 40px; }
.center-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  min-height: 160px;
  color: #6e6e73;
}
.spinner {
  width: 22px; height: 22px;
  border: 2px solid #e5e5ea;
  border-top-color: #1d1d1f;
  border-radius: 50%;
  animation: spin .8s linear infinite;
}
@keyframes spin { to { transform: rotate(360deg); } }
.error-text { color: #dc2626; margin: 0; }
.success-text { color: #10b981; margin: 0 0 8px; }

.form-panel {
  background: #f9f9fb;
  border: 1px solid #e5e5ea;
  border-radius: 14px;
  padding: 20px 22px;
  margin-top: 16px;
}
.form-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 14px 16px; }
.field { display: flex; flex-direction: column; gap: 6px; }
.field label { font-size: 12px; color: #6e6e73; }
.form-actions { display: flex; gap: 10px; margin-top: 18px; }

@media (max-width: 960px) {
  .info-grid { grid-template-columns: 1fr 1fr; }
  .lifecycle { flex-wrap: wrap; }
  .form-grid { grid-template-columns: 1fr 1fr; }
}
</style>