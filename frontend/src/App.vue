<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch, nextTick } from 'vue'
import { http } from './api/http'

// ================= 全局状态 =================
const activeTab = ref('dashboard')
const loading = ref(true)
const tableLoading = ref(false)
const errorMsg = ref('')

// ================= 看板状态 =================
const dashboardData = ref({
  totalOutput: 0, passRate: 0, defectRate: 0, grades: [], results: []
})
const currentPage = ref(1)
const pageSize = ref(5)
const totalItems = ref(0)
const totalPages = ref(0)
const selectedGrade = ref('')

// ================= 工单状态 =================
const ordersData = ref([])
const ordersLoading = ref(false)

// ================= AI 简报状态 =================
const aiUser = ref('USER-001')
const aiScope = ref('batch')
const aiBatchNo = ref('BATCH-DEMO-001')
const aiLoading = ref(false)
const aiErrorMsg = ref('')
const aiReport = ref(null)

// ================= 看板逻辑 =================
async function fetchDashboardData(isInitial = false) {
  if (isInitial) loading.value = true
  else tableLoading.value = true
  errorMsg.value = ''
  
  try {
    if (isInitial) {
      const summary = await http.get('/dashboard/summary')
      const dist = summary.grade_distribution || {}
      dashboardData.value.totalOutput = summary.inspected_count || 0
      dashboardData.value.passRate = summary.qualified_rate_pct || 0
      dashboardData.value.defectRate = summary.defect_rate_pct || 0
      dashboardData.value.grades = [
        { name: 'A级', value: dist.A || 0 },
        { name: 'B级', value: dist.B || 0 },
        { name: 'C级', value: dist.C || 0 },
        { name: '废品', value: dist.REJECT || 0 }
      ]
    }

    const params = { page: currentPage.value, page_size: pageSize.value, is_final: true }
    if (selectedGrade.value) params.allocated_grade = selectedGrade.value
    
    const inspections = await http.get('/inspections', { params })
    totalItems.value = inspections.total || 0
    totalPages.value = inspections.pages || 0
    dashboardData.value.results = (inspections.items || []).map(item => ({
      cellCode: item.cell_code,
      capacity: (item.actual_capacity * 1000).toFixed(1),
      resistance: item.acir_value,
      grade: item.allocated_grade === 'REJECT' ? '废品' : item.allocated_grade + '级'
    }))
  } catch (error) {
    let friendlyMsg = '获取数据时发生未知错误'
    if (error.message.includes('Network Error')) friendlyMsg = '无法连接到后端服务器，请确认后端服务是否已启动。'
    else if (error.message) friendlyMsg = error.message
    errorMsg.value = friendlyMsg
  } finally {
    loading.value = false
    tableLoading.value = false
    if (isInitial) nextTick(() => setTimeout(() => renderChart(), 100))
  }
}

function changePage(delta) {
  const newPage = currentPage.value + delta
  if (newPage >= 1 && newPage <= totalPages.value) {
    currentPage.value = newPage
    fetchDashboardData(false)
  }
}

function handleGradeChange() {
  currentPage.value = 1
  fetchDashboardData(false)
}

// ================= 工单逻辑 =================
async function fetchOrdersData() {
  ordersLoading.value = true
  try {
    const res = await http.get('/orders', { params: { page: 1, page_size: 20 } })
    ordersData.value = res.items || []
  } catch (error) {
    console.error('获取工单失败', error)
  } finally {
    ordersLoading.value = false
  }
}

// ================= AI 简报逻辑 =================
async function fetchLatestAiReport() {
  if (aiReport.value) return
  aiLoading.value = true
  aiErrorMsg.value = ''
  try {
    const params = aiScope.value === 'batch' ? { scope: 'batch', batch_no: aiBatchNo.value } : { scope: 'global' }
    const res = await http.get('/ai/quality-report/latest', { params })
    aiReport.value = res
  } catch (error) {
    if (!error.message.includes('尚未生成')) {
      aiErrorMsg.value = error.message
    }
  } finally {
    aiLoading.value = false
  }
}

async function generateAiReport(forceRefresh = false) {
  aiLoading.value = true
  aiErrorMsg.value = ''
  try {
    const body = {
      scope: aiScope.value,
      include_suggestions: true,
      force_refresh: forceRefresh,
      allow_fallback: true
    }
    if (aiScope.value === 'batch') body.batch_no = aiBatchNo.value

    const res = await http.post('/ai/quality-report', body, {
      timeout: 45000,
      headers: { 'X-User-Id': aiUser.value }
    })
    aiReport.value = res
  } catch (error) {
    aiErrorMsg.value = error.message
  } finally {
    aiLoading.value = false
  }
}

watch(activeTab, (newVal) => {
  if (newVal === 'orders' && ordersData.value.length === 0) fetchOrdersData()
  else if (newVal === 'ai') fetchLatestAiReport()
  else if (newVal === 'dashboard') nextTick(() => { renderChart() })
})

// ================= ECharts 逻辑 =================
const gradeColors = { 'A级': '#10b981', 'B级': '#3b82f6', 'C级': '#f59e0b', '废品': '#ef4444' }
const chartRef = ref(null)
let chart = null
let resizeObserver = null
const hasChartData = computed(() => dashboardData.value.totalOutput > 0)
const integerFormatter = new Intl.NumberFormat('zh-CN')
function formatPercent(value) { return (value === null || typeof value !== 'number') ? '—' : value.toFixed(1) + '%' }
function getGradeColor(grade) { return gradeColors[grade] ?? '#6b7280' }

async function renderChart() {
  if (!chartRef.value) return
  const echarts = await import('echarts')
  if (chart) chart.dispose()
  chart = echarts.init(chartRef.value)
  chart.setOption({
    tooltip: { trigger: 'item', formatter: '{b}<br/>{c} 个（{d}%）', confine: true },
    legend: { type: 'scroll', bottom: 0, left: 'center' },
    series: [{
      id: 'grade-distribution', type: 'pie', radius: ['38%', '65%'], center: ['50%', '44%'],
      avoidLabelOverlap: true, stillShowZeroSum: false, label: { show: false },
      emphasis: { label: { show: true, formatter: '{b}\n{d}%', fontSize: 16, fontWeight: 'bold' } },
      itemStyle: { borderRadius: 5, borderColor: '#fff', borderWidth: 2 },
      data: dashboardData.value.grades.map((item) => ({
        name: item.name, value: item.value, itemStyle: { color: getGradeColor(item.name) }
      }))
    }]
  })
  if (typeof ResizeObserver !== 'undefined' && !resizeObserver) {
    resizeObserver = new ResizeObserver(() => chart?.resize())
    resizeObserver.observe(chartRef.value)
  }
}

function getOrderStatusText(status) {
  const map = { 'CREATED': '已创建', 'RELEASED': '已下达', 'PROD': '生产中', 'DONE': '已完成' }
  return map[status] || status
}
function getOrderStatusColor(status) {
  const map = { 'CREATED': '#6b7280', 'RELEASED': '#3b82f6', 'PROD': '#f59e0b', 'DONE': '#10b981' }
  return map[status] || '#6b7280'
}
// 去除彩色的严重度，改为纯文本大写
function formatSeverity(severity) {
  const map = { high: '高', medium: '中', low: '低', info: '信息' }
  return map[severity] || severity
}

onMounted(async () => {
  await fetchDashboardData(true)
})

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  chart?.dispose()
  chart = null
})
</script>

<template>
  <main class="dashboard-page">
    <header class="top-nav">
      <div class="logo">电池 MES 质检系统</div>
      <div class="tabs">
        <button :class="['tab-btn', { active: activeTab === 'dashboard' }]" @click="activeTab = 'dashboard'">生产总览</button>
        <button :class="['tab-btn', { active: activeTab === 'orders' }]" @click="activeTab = 'orders'">工单管理</button>
        <button :class="['tab-btn', { active: activeTab === 'ai' }]" @click="activeTab = 'ai'">AI 质量简报</button>
      </div>
    </header>

    <!-- ================= 选项卡 1：生产看板 ================= -->
    <div v-show="activeTab === 'dashboard'" class="dashboard-content">
      <div v-if="loading" class="loading-container"><div class="spinner"></div><p>正在加载初始数据...</p></div>
      <div v-else-if="errorMsg" class="simple-error-container">
        <p class="error-text">{{ errorMsg }}</p>
        <button @click="fetchDashboardData(true)" class="simple-error-btn">重新加载</button>
      </div>
      <div v-else>
        <section class="cards">
          <article class="card"><h2 class="card-label">已检测电芯数</h2><div class="card-value text-blue">{{ integerFormatter.format(dashboardData.totalOutput) }} <span class="card-unit">个</span></div></article>
          <article class="card"><h2 class="card-label">A级占比</h2><div class="card-value text-green">{{ formatPercent(dashboardData.passRate) }}</div></article>
          <article class="card"><h2 class="card-label">不良率</h2><div class="card-value text-red">{{ formatPercent(dashboardData.defectRate) }}</div></article>
        </section>
        <section class="panel">
          <div class="panel-header"><h2>档位分布</h2></div>
          <div class="chart-wrapper"><div ref="chartRef" class="chart"></div><div v-if="!hasChartData" class="chart-empty">暂无统计数据</div></div>
        </section>
        <section class="panel">
          <div class="panel-header">
            <h2>电芯分选结果明细（最终定档）</h2>
            <div style="display: flex; align-items: center; gap: 12px;">
              <select v-model="selectedGrade" @change="handleGradeChange" class="grade-select">
                <option value="">全部档位</option><option value="A">仅看 A级</option><option value="B">仅看 B级</option><option value="C">仅看 C级</option><option value="REJECT">仅看 废品</option>
              </select>
              <span class="panel-description">共 {{ totalItems }} 条记录</span>
            </div>
          </div>
          <div v-if="tableLoading" class="table-loading"><div class="spinner" style="width: 20px; height: 20px; border-width: 2px;"></div><span>正在加载第 {{ currentPage }} 页数据...</span></div>
          <div v-show="!tableLoading">
            <div class="table-wrapper">
              <table>
                <thead><tr><th>电芯条码</th><th class="numeric">放电容量（mAh）</th><th class="numeric">内阻（mΩ）</th><th>分选结果</th></tr></thead>
                <tbody>
                  <tr v-for="row in dashboardData.results" :key="row.cellCode">
                    <td class="cell-code">{{ row.cellCode }}</td><td class="numeric">{{ row.capacity }}</td><td class="numeric">{{ row.resistance }}</td>
                    <td><span class="grade-text" :style="{ color: getGradeColor(row.grade) }">{{ row.grade }}</span></td>
                  </tr>
                  <tr v-if="dashboardData.results.length === 0"><td colspan="4" class="table-empty">暂无数据</td></tr>
                </tbody>
              </table>
            </div>
            <div class="pagination">
              <span class="page-info">第 {{ currentPage }} 页 / 共 {{ totalPages }} 页</span>
              <div class="page-buttons">
                <button @click="changePage(-1)" :disabled="currentPage === 1" class="page-btn">上一页</button>
                <button @click="changePage(1)" :disabled="currentPage === totalPages" class="page-btn">下一页</button>
              </div>
            </div>
          </div>
        </section>
      </div>
    </div>

    <!-- ================= 选项卡 2：工单管理 ================= -->
    <div v-show="activeTab === 'orders'" class="dashboard-content">
      <div class="page-header"><div><h1>生产工单状态看板</h1><p class="page-description">监控各批次工单的执行进度与生命周期</p></div></div>
      <section class="panel">
        <div v-if="ordersLoading" class="loading-container" style="min-height: 200px;"><div class="spinner"></div><p>加载工单数据中...</p></div>
        <div v-else class="table-wrapper">
          <table>
            <thead><tr><th>工单编号</th><th>批次号</th><th>型号</th><th class="numeric">计划数量</th><th class="numeric">已完成</th><th>工单状态</th></tr></thead>
            <tbody>
              <tr v-for="order in ordersData" :key="order.order_id">
                <td class="cell-code">{{ order.order_no }}</td><td>{{ order.batch_no }}</td><td>{{ order.model_id }}</td>
                <td class="numeric">{{ order.target_quantity }}</td><td class="numeric">{{ order.completed_quantity }}</td>
                <td><span class="status-badge">{{ getOrderStatusText(order.order_status) }}</span></td>
              </tr>
              <tr v-if="ordersData.length === 0"><td colspan="6" class="table-empty">暂无工单数据</td></tr>
            </tbody>
          </table>
        </div>
      </section>
    </div>

    <!-- ================= 选项卡 3：AI 质量简报 ================= -->
    <div v-show="activeTab === 'ai'" class="dashboard-content">
      <div class="page-header">
        <div><h1>AI 质量智能诊断简报</h1><p class="page-description">基于结构化质量数据的智能分析与操作建议</p></div>
      </div>

      <section class="panel" style="padding: 16px 20px;">
        <div class="ai-toolbar">
          <div class="ai-controls">
            <label>范围：</label>
            <select v-model="aiScope" class="grade-select" style="margin-right: 8px;">
              <option value="batch">指定批次</option>
              <option value="global">全局范围</option>
            </select>
            <input v-if="aiScope === 'batch'" v-model="aiBatchNo" type="text" class="grade-select" style="width: 160px;" placeholder="批次号">
            <label style="margin-left: 16px;">当前用户：</label>
            <select v-model="aiUser" class="grade-select">
              <option value="USER-001">USER-001 (ADMIN)</option>
              <option value="USER-002">USER-002 (QC)</option>
              <option value="USER-003">USER-003 (LEADER - 无权限)</option>
            </select>
          </div>
          <div>
            <button @click="generateAiReport(false)" :disabled="aiLoading" class="primary-btn">
              {{ aiLoading ? '生成中...' : '生成简报' }}
            </button>
            <button @click="generateAiReport(true)" :disabled="aiLoading" class="secondary-btn" style="margin-left: 8px;">
              重新生成
            </button>
          </div>
        </div>
        <p class="ai-disclaimer">提示：内容由大模型或规则引擎生成，仅供参考，不构成最终质量判定。</p>
      </section>

      <div v-if="aiLoading" class="loading-container" style="min-height: 300px;">
        <div class="spinner"></div>
        <p>正在采集数据、模型分析中，通常需要几秒到半分钟...</p>
      </div>
      <div v-else-if="aiErrorMsg" class="simple-error-container">
        <p class="error-text">{{ aiErrorMsg }}</p>
        <button @click="generateAiReport(false)" class="simple-error-btn">重试</button>
      </div>

      <div v-else-if="aiReport">
        <section v-if="aiReport.status === 'NO_DATA'" class="panel" style="text-align: center; padding: 40px;">
          <h2 style="color: #6b7280;">当前范围暂无检测数据</h2>
          <p style="margin-top: 12px; color: #9ca3af;">{{ aiReport.hint }}</p>
        </section>

        <section v-else class="panel ai-report-card">
          <!-- 头部状态标签（去除彩色背景） -->
          <div class="ai-report-header">
            <div class="ai-tags">
              <span class="tag-plain">规则版</span>
              <span v-if="aiReport.cached" class="tag-plain">缓存</span>
              <span class="text-muted">生成于 {{ aiReport.generated_at }}</span>
            </div>
            <div class="ai-kpi-brief">
              合格率 {{ aiReport.kpi.qualified_rate_pct }}% | 不良率 {{ aiReport.kpi.defect_rate_pct }}%
            </div>
          </div>

          <div class="ai-section">
            <h3 class="ai-section-title">总体评价</h3>
            <p class="ai-summary">{{ aiReport.narrative.summary }}</p>
          </div>

          <!-- 关键发现（去掉彩色圆点） -->
          <div class="ai-section" v-if="aiReport.findings && aiReport.findings.length > 0">
            <h3 class="ai-section-title">关键发现</h3>
            <ul class="ai-list">
              <li v-for="f in aiReport.findings" :key="f.id" class="ai-list-item">
                <span class="text-tag">[{{ formatSeverity(f.severity) }}]</span> {{ f.title }}
              </li>
            </ul>
          </div>

          <!-- 可能原因 -->
          <div class="ai-section" v-if="aiReport.narrative.root_cause_hypotheses && aiReport.narrative.root_cause_hypotheses.length > 0">
            <h3 class="ai-section-title">可能原因 (假设)</h3>
            <ul class="ai-list">
              <li v-for="(h, idx) in aiReport.narrative.root_cause_hypotheses" :key="idx" class="ai-list-item">
                {{ h.hypothesis }} 
                <span class="tag-plain">置信度：{{ h.confidence }}</span>
              </li>
            </ul>
          </div>

          <!-- 操作建议（P1/P2/P3 统一变灰） -->
          <div class="ai-section" v-if="aiReport.narrative.actions && aiReport.narrative.actions.length > 0">
            <h3 class="ai-section-title">操作建议</h3>
            <ul class="ai-list">
              <li v-for="(a, idx) in aiReport.narrative.actions" :key="idx" class="ai-list-item">
                <span class="tag-plain">{{ a.priority }}</span>
                <span class="text-tag">【{{ a.target_role }}】</span> {{ a.action }}
              </li>
            </ul>
          </div>

          <!-- 风险与数据缺口 -->
          <div class="ai-flex-row">
            <div class="ai-section" v-if="aiReport.narrative.risks && aiReport.narrative.risks.length > 0" style="flex: 1;">
              <h3 class="ai-section-title">风险提示</h3>
              <ul class="ai-list"><li v-for="(r, idx) in aiReport.narrative.risks" :key="idx">{{ r }}</li></ul>
            </div>
            <div class="ai-section" v-if="aiReport.narrative.data_gaps && aiReport.narrative.data_gaps.length > 0" style="flex: 1;">
              <h3 class="ai-section-title">数据缺口</h3>
              <ul class="ai-list"><li v-for="(d, idx) in aiReport.narrative.data_gaps" :key="idx">{{ d }}</li></ul>
            </div>
          </div>

          <div class="ai-footer">
            耗时：采集 {{ (aiReport.timings_ms.collect / 1000).toFixed(1) }} 秒 · 
            模型 {{ (aiReport.timings_ms.llm / 1000).toFixed(1) }} 秒 · 
            合计 {{ (aiReport.timings_ms.total / 1000).toFixed(1) }} 秒
          </div>
        </section>
      </div>
      
      <div v-else class="simple-error-container" style="color: #6b7280;">
        <p>该范围尚未生成过简报，请点击上方“生成简报”按钮。</p>
      </div>
    </div>
  </main>
</template>

<style>
html, body { margin: 0; min-width: 320px; min-height: 100%; }
body { display: block; background: #f3f6fb; }
#app { width: 100%; max-width: none; margin: 0; padding: 0; text-align: left; }
</style>

<style scoped>
/* ================= 全局统一基础样式 ================= */
.dashboard-page, .dashboard-page * { box-sizing: border-box; }
.dashboard-page { min-height: 100vh; padding: 24px; background: #f8fafc; color: #1e293b; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Microsoft YaHei', sans-serif; font-size: 14px; line-height: 1.5; }
.dashboard-content { max-width: 1440px; margin: 0 auto; }
h1 { margin: 0; font-size: 24px; font-weight: 600; color: #0f172a; }
h2 { margin: 0; font-size: 16px; font-weight: 600; color: #0f172a; }
h3 { margin: 0; font-size: 14px; font-weight: 600; color: #334155; }
p { margin: 0; }

.page-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; margin-bottom: 24px; }
.page-description { margin-top: 6px; color: #64748b; font-size: 13px; }
.text-muted { color: #64748b; font-size: 13px; }
.text-tag { font-weight: 500; color: #334155; }

/* 顶部导航 */
.top-nav { max-width: 1440px; margin: 0 auto 24px auto; display: flex; justify-content: space-between; align-items: center; background: #fff; padding: 12px 24px; border-radius: 8px; border: 1px solid #e2e8f0; }
.logo { font-size: 18px; font-weight: 600; color: #0f172a; }
.tabs { display: flex; gap: 8px; }
.tab-btn { padding: 8px 16px; font-size: 14px; border: none; border-radius: 6px; cursor: pointer; background: transparent; color: #64748b; transition: all 0.2s; }
.tab-btn:hover { background: #f1f5f9; color: #0f172a; }
.tab-btn.active { background: #e2e8f0; color: #0f172a; font-weight: 600; }

/* 卡片与面板 */
.cards { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; margin-bottom: 24px; }
.card, .panel { background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 20px; }
.card-label { color: #64748b; font-size: 13px; margin-bottom: 8px; }
.card-value { font-size: 28px; font-weight: 600; color: #0f172a; }
.card-unit { font-size: 13px; color: #64748b; font-weight: normal; margin-left: 4px; }
.text-blue { color: #2563eb; } .text-green { color: #16a34a; } .text-red { color: #dc2626; }
.panel { margin-bottom: 24px; }
.panel-header { display: flex; align-items: center; justify-content: space-between; margin-bottom: 16px; }

/* 图表 */
.chart-wrapper { position: relative; } .chart { width: 100%; height: 320px; }
.chart-empty { position: absolute; inset: 0; display: grid; place-items: center; color: #94a3b8; }

/* 表格 */
.table-wrapper { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td { padding: 12px; border-bottom: 1px solid #e2e8f0; text-align: left; }
th { color: #64748b; font-weight: 500; background: #f8fafc; }
.numeric { text-align: right; font-variant-numeric: tabular-nums; }
.cell-code { font-family: Consolas, monospace; color: #334155; }
.table-empty { padding: 40px; text-align: center; color: #94a3b8; }
.status-badge { color: #475569; border: 1px solid #cbd5e1; padding: 2px 8px; border-radius: 4px; font-size: 12px; }

/* 筛选与分页 */
.grade-select { padding: 6px 12px; border: 1px solid #cbd5e1; border-radius: 6px; background: #fff; color: #334155; font-size: 13px; outline: none; }
.grade-select:focus { border-color: #94a3b8; }
.pagination { display: flex; justify-content: space-between; align-items: center; margin-top: 16px; padding-top: 16px; border-top: 1px solid #e2e8f0; }
.page-info { color: #64748b; font-size: 13px; }
.page-buttons { display: flex; gap: 8px; }
.page-btn { padding: 6px 12px; background: #fff; border: 1px solid #cbd5e1; border-radius: 6px; color: #334155; cursor: pointer; font-size: 13px; }
.page-btn:hover:not(:disabled) { background: #f1f5f9; }
.page-btn:disabled { background: #f8fafc; color: #cbd5e1; cursor: not-allowed; }

/* 加载与报错 */
.loading-container { display: flex; flex-direction: column; align-items: center; justify-content: center; min-height: 40vh; color: #64748b; }
.spinner { width: 32px; height: 32px; border: 3px solid #e2e8f0; border-top-color: #64748b; border-radius: 50%; animation: spin 1s linear infinite; margin-bottom: 16px; }
@keyframes spin { to { transform: rotate(360deg); } }
.table-loading { display: flex; flex-direction: column; align-items: center; padding: 40px 0; color: #64748b; gap: 12px; }
.simple-error-container { display: flex; flex-direction: column; align-items: center; justify-content: center; min-height: 40vh; }
.error-text { color: #dc2626; margin-bottom: 20px; font-size: 14px; }
.simple-error-btn { background: #dc2626; color: #fff; border: none; padding: 8px 20px; font-size: 13px; border-radius: 6px; cursor: pointer; }

/* ================= AI 简报极简样式 ================= */
.ai-toolbar { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 16px; }
.ai-controls { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.ai-disclaimer { margin-top: 12px; font-size: 12px; color: #94a3b8; }
.primary-btn { background: #0f172a; color: #fff; border: none; padding: 8px 16px; border-radius: 6px; cursor: pointer; font-size: 13px; }
.primary-btn:hover:not(:disabled) { background: #334155; }
.primary-btn:disabled { background: #94a3b8; cursor: not-allowed; }
.secondary-btn { background: #fff; color: #334155; border: 1px solid #cbd5e1; padding: 8px 16px; border-radius: 6px; cursor: pointer; font-size: 13px; }
.secondary-btn:hover:not(:disabled) { background: #f1f5f9; }

.ai-report-card { padding: 24px; }
.ai-report-header { display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid #e2e8f0; padding-bottom: 16px; margin-bottom: 20px; }
.ai-tags { display: flex; align-items: center; gap: 8px; }
.ai-kpi-brief { font-size: 14px; font-weight: 500; color: #0f172a; }
.ai-section { margin-bottom: 24px; }
.ai-section-title { font-size: 14px; font-weight: 600; color: #0f172a; margin-bottom: 12px; }
.ai-summary { background: #f8fafc; padding: 16px; border-radius: 6px; border: 1px solid #e2e8f0; color: #334155; line-height: 1.6; }
.ai-list { list-style: none; padding: 0; margin: 0; }
.ai-list-item { margin-bottom: 8px; display: flex; align-items: flex-start; gap: 8px; color: #334155; line-height: 1.5; }
.ai-list-item:last-child { margin-bottom: 0; }

/* 纯灰阶标签，彻底干掉彩色 */
.tag-plain { font-size: 12px; color: #64748b; background: #f1f5f9; padding: 2px 8px; border-radius: 4px; border: 1px solid #e2e8f0; white-space: nowrap; }

.ai-flex-row { display: flex; gap: 24px; margin-bottom: 24px; }
.ai-footer { border-top: 1px solid #e2e8f0; padding-top: 16px; font-size: 12px; color: #94a3b8; text-align: right; }

@media (max-width: 768px) { .dashboard-page { padding: 16px; } .page-header, .ai-toolbar, .ai-flex-row { flex-direction: column; align-items: flex-start; } .cards { grid-template-columns: 1fr; } }
</style>