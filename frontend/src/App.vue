<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch, nextTick } from 'vue'
import { http } from './api/http'

// ================= 全局状态 =================
const activeTab = ref('dashboard') // 'dashboard' | 'orders' | 'ai'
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
    if (error.message.includes('Network Error')) friendlyMsg = '无法连接到后端服务器，请确认后端服务（8000端口）是否已启动。'
    else if (error.message) friendlyMsg = error.message
    errorMsg.value = friendlyMsg
  } finally {
    loading.value = false
    tableLoading.value = false
    if (isInitial) {
      nextTick(() => setTimeout(() => renderChart(), 100))
    }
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
<<<<<<< HEAD
    const res = await http.get('/orders', { params: { page: 1, page_size: 20 } })
    ordersData.value = res.items || []
=======
    const result = unwrapResponse(
      await http.get('/orders', {
        params: { page: 1, page_size: 20 }
      })
    )
    if (disposed) return

    if (!Array.isArray(result.items)) {
      throw new Error('工单接口缺少 items 数组')
    }

    // 按工单编号升序展示，保留客户端排序兜底。
    ordersData.value = result.items
      .slice()
      .sort((a, b) =>
        (a.order_no ?? '').localeCompare(b.order_no ?? '')
      )
    ordersLoaded.value = true
>>>>>>> 90850e5b69587c73ccfee18d29afac3e28f957c4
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
function getSeverityColor(severity) {
  const map = { high: '#ef4444', medium: '#f59e0b', low: '#10b981', info: '#6b7280' }
  return map[severity] || '#6b7280'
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
                <td><span class="status-badge" :style="{ backgroundColor: getOrderStatusColor(order.order_status) + '20', color: getOrderStatusColor(order.order_status), border: '1px solid ' + getOrderStatusColor(order.order_status) }">{{ getOrderStatusText(order.order_status) }}</span></td>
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

      <!-- 操作栏 -->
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

      <!-- 加载中 / 报错 -->
      <div v-if="aiLoading" class="loading-container" style="min-height: 300px;">
        <div class="spinner"></div>
        <p>正在采集数据、模型分析中，通常需要几秒到半分钟...</p>
      </div>
      <div v-else-if="aiErrorMsg" class="simple-error-container">
        <p class="error-text">{{ aiErrorMsg }}</p>
        <button @click="generateAiReport(false)" class="simple-error-btn">重试</button>
      </div>

      <!-- 简报内容渲染 -->
      <div v-else-if="aiReport">
        <!-- NO_DATA 状态 -->
        <section v-if="aiReport.status === 'NO_DATA'" class="panel" style="text-align: center; padding: 40px;">
          <h2 style="color: #6b7280;">当前范围暂无检测数据</h2>
          <p style="margin-top: 12px; color: #9ca3af;">{{ aiReport.hint }}</p>
        </section>

        <!-- OK / FALLBACK 状态 -->
        <section v-else class="panel ai-report-card">
          <!-- 头部状态标签 -->
          <div class="ai-report-header">
            <div class="ai-tags">
              <span v-if="aiReport.status === 'OK'" class="status-badge" style="background:#dbeafe; color:#1d4ed8; border:1px solid #93c5fd;">AI 生成 ({{ aiReport.llm.model }})</span>
              <span v-else class="status-badge" style="background:#fef3c7; color:#b45309; border:1px solid #fcd34d;">规则版 (降级)</span>
              <span v-if="aiReport.cached" class="status-badge" style="background:#f3f4f6; color:#4b5563; border:1px solid #d1d5db;">命中缓存</span>
              <span class="panel-description" style="margin-left: 12px;">生成于 {{ aiReport.generated_at }}</span>
            </div>
            <div class="ai-kpi-brief">
              合格率 {{ aiReport.kpi.qualified_rate_pct }}% | 不良率 {{ aiReport.kpi.defect_rate_pct }}%
            </div>
          </div>
          <p v-if="aiReport.status === 'FALLBACK' && aiReport.llm.error" class="ai-fallback-reason">
            (模型不可用原因：{{ aiReport.llm.error.message }})
          </p>

          <!-- 总体评价 -->
          <div class="ai-section">
            <h3 class="ai-section-title">总体评价</h3>
            <p class="ai-summary">{{ aiReport.narrative.summary }}</p>
          </div>

          <!-- 关键发现 -->
          <div class="ai-section" v-if="aiReport.findings && aiReport.findings.length > 0">
            <h3 class="ai-section-title">关键发现</h3>
            <ul class="ai-list">
              <li v-for="f in aiReport.findings" :key="f.id" class="ai-list-item">
                <span class="severity-dot" :style="{ backgroundColor: getSeverityColor(f.severity) }"></span>
                <strong>[{{ f.severity.toUpperCase() }}]</strong> {{ f.title }}
              </li>
            </ul>
          </div>

          <!-- 可能原因 -->
          <div class="ai-section" v-if="aiReport.narrative.root_cause_hypotheses && aiReport.narrative.root_cause_hypotheses.length > 0">
            <h3 class="ai-section-title">可能原因 (假设)</h3>
            <ul class="ai-list">
              <li v-for="(h, idx) in aiReport.narrative.root_cause_hypotheses" :key="idx" class="ai-list-item">
                {{ h.hypothesis }} 
                <span class="ai-badge-conf">置信度：{{ h.confidence }}</span>
              </li>
            </ul>
          </div>

          <!-- 操作建议 -->
          <div class="ai-section" v-if="aiReport.narrative.actions && aiReport.narrative.actions.length > 0">
            <h3 class="ai-section-title">操作建议</h3>
            <ul class="ai-list">
              <li v-for="(a, idx) in aiReport.narrative.actions" :key="idx" class="ai-list-item">
                <span class="ai-badge-priority" :class="'p-' + a.priority.toLowerCase()">{{ a.priority }}</span>
                <strong>【{{ a.target_role }}】</strong> {{ a.action }}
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

          <!-- 底部耗时信息 -->
          <div class="ai-footer">
            耗时：采集 {{ (aiReport.timings_ms.collect / 1000).toFixed(1) }} 秒 · 
            模型 {{ (aiReport.timings_ms.llm / 1000).toFixed(1) }} 秒 · 
            合计 {{ (aiReport.timings_ms.total / 1000).toFixed(1) }} 秒
          </div>
        </section>
      </div>
      
      <!-- 尚未生成过 -->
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
/* 样式没变，直接沿用你之前的即可 */
.dashboard-page, .dashboard-page * { box-sizing: border-box; }
.dashboard-page { min-height: 100vh; padding: 24px; background: #f3f6fb; color: #1f2937; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Microsoft YaHei', sans-serif; line-height: 1.5; }
.dashboard-content { max-width: 1440px; margin: 0 auto; }
.page-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; margin-bottom: 24px; }
.page-header h1 { margin: 0; font-size: 26px; line-height: 1.4; }
.page-description { margin: 8px 0 0; color: #6b7280; font-size: 14px; }
.top-nav { max-width: 1440px; margin: 0 auto 24px auto; display: flex; justify-content: space-between; align-items: center; background: #fff; padding: 12px 24px; border-radius: 12px; box-shadow: 0 2px 8px rgb(0 0 0 / 4%); }
.logo { font-size: 20px; font-weight: bold; color: #1f2937; }
.tabs { display: flex; gap: 12px; }
.tab-btn { padding: 8px 20px; font-size: 15px; font-weight: 500; border: none; border-radius: 8px; cursor: pointer; background: transparent; color: #6b7280; transition: all 0.2s; }
.tab-btn:hover { background: #f3f4f6; color: #1f2937; }
.tab-btn.active { background: #3b82f6; color: #fff; box-shadow: 0 2px 4px rgb(59 130 246 / 30%); }
.cards { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; margin-bottom: 24px; }
.card, .panel { min-width: 0; padding: 20px; border: 1px solid #e5e7eb; border-radius: 12px; background: #fff; box-shadow: 0 2px 8px rgb(0 0 0 / 4%); }
.card-label { margin: 0 0 8px; color: #6b7280; font-size: 14px; font-weight: 500; }
.card-value { font-size: 34px; font-weight: 700; line-height: 1.3; font-variant-numeric: tabular-nums; }
.card-unit { margin-left: 4px; color: #6b7280; font-size: 14px; font-weight: 400; }
.text-blue { color: #2563eb; } .text-green { color: #047857; } .text-red { color: #dc2626; }
.panel { margin-bottom: 24px; }
.panel-header { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px 16px; margin-bottom: 16px; }
.panel-header h2 { margin: 0; font-size: 18px; }
.panel-description { color: #6b7280; font-size: 13px; }
.chart-wrapper { position: relative; } .chart { width: 100%; height: 360px; }
.chart-empty { position: absolute; inset: 0; display: grid; place-items: center; background: #fff; color: #6b7280; font-size: 14px; }
.table-wrapper { overflow-x: auto; }
table { width: 100%; min-width: 640px; border-collapse: collapse; font-size: 14px; }
th, td { padding: 14px 12px; border-bottom: 1px solid #e5e7eb; text-align: left; white-space: nowrap; }
th { background: #f9fafb; color: #4b5563; font-weight: 600; }
.numeric { text-align: right; font-variant-numeric: tabular-nums; }
.cell-code { font-family: Consolas, 'Courier New', monospace; }
.grade-text { font-weight: 700; }
.table-empty { padding: 40px 12px; color: #6b7280; text-align: center; }
.status-badge { padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; display: inline-block; }
.grade-select { padding: 6px 12px; border: 1px solid #d1d5db; border-radius: 6px; background-color: #fff; color: #374151; font-size: 14px; cursor: pointer; outline: none; }
.grade-select:focus { border-color: #3b82f6; }
.pagination { display: flex; justify-content: space-between; align-items: center; margin-top: 20px; padding-top: 16px; border-top: 1px solid #f3f4f6; }
.page-info { color: #6b7280; font-size: 14px; } .page-buttons { display: flex; gap: 8px; }
.page-btn { padding: 6px 16px; background: #fff; border: 1px solid #d1d5db; border-radius: 6px; color: #374151; cursor: pointer; transition: all 0.2s; font-size: 14px; }
.page-btn:hover:not(:disabled) { background: #f3f4f6; border-color: #9ca3af; }
.page-btn:disabled { background: #f9fafb; color: #d1d5db; cursor: not-allowed; border-color: #e5e7eb; }
.loading-container { display: flex; flex-direction: column; justify-content: center; align-items: center; min-height: 60vh; color: #6b7280; font-size: 18px; }
.spinner { width: 40px; height: 40px; border: 4px solid #e5e7eb; border-top-color: #3b82f6; border-radius: 50%; animation: spin 1s linear infinite; margin-bottom: 16px; }
@keyframes spin { to { transform: rotate(360deg); } }
.table-loading { display: flex; flex-direction: column; justify-content: center; align-items: center; padding: 60px 0; color: #3b82f6; font-size: 15px; gap: 12px; }
.simple-error-container { display: flex; flex-direction: column; align-items: center; justify-content: center; min-height: 50vh; }
.error-text { color: #dc2626; font-size: 16px; margin-bottom: 20px; text-align: center; }
.simple-error-btn { background: #dc2626; color: #fff; border: none; padding: 8px 24px; font-size: 14px; border-radius: 6px; cursor: pointer; }
.ai-toolbar { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 16px; }
.ai-controls { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; font-size: 14px; color: #374151; }
.ai-disclaimer { margin: 12px 0 0 0; font-size: 12px; color: #9ca3af; }
.primary-btn { background: #3b82f6; color: #fff; border: none; padding: 8px 20px; border-radius: 6px; cursor: pointer; font-weight: 500; transition: 0.2s; }
.primary-btn:hover:not(:disabled) { background: #2563eb; }
.primary-btn:disabled { background: #93c5fd; cursor: not-allowed; }
.secondary-btn { background: #fff; color: #374151; border: 1px solid #d1d5db; padding: 8px 20px; border-radius: 6px; cursor: pointer; transition: 0.2s; }
.secondary-btn:hover:not(:disabled) { background: #f3f4f6; }
.ai-report-card { padding: 32px; }
.ai-report-header { display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid #f3f4f6; padding-bottom: 16px; margin-bottom: 24px; }
.ai-tags { display: flex; align-items: center; gap: 8px; }
.ai-kpi-brief { font-size: 15px; font-weight: bold; color: #1f2937; }
.ai-fallback-reason { font-size: 13px; color: #b45309; margin-top: -16px; margin-bottom: 24px; }
.ai-section { margin-bottom: 24px; }
.ai-section-title { font-size: 16px; font-weight: 600; color: #374151; margin: 0 0 12px 0; display: flex; align-items: center; gap: 8px; }
.ai-summary { font-size: 15px; line-height: 1.7; color: #1f2937; background: #f8fafc; padding: 16px; border-radius: 8px; margin: 0; }
.ai-list { list-style: none; padding: 0; margin: 0; }
.ai-list-item { font-size: 14px; line-height: 1.6; margin-bottom: 8px; display: flex; align-items: flex-start; gap: 8px; }
.ai-list-item:last-child { margin-bottom: 0; }
.severity-dot { width: 8px; height: 8px; border-radius: 50%; margin-top: 6px; flex-shrink: 0; }
.ai-badge-conf { font-size: 12px; background: #e5e7eb; color: #4b5563; padding: 2px 6px; border-radius: 4px; margin-left: 8px; vertical-align: middle; }
.ai-badge-priority { font-size: 12px; font-weight: bold; padding: 2px 6px; border-radius: 4px; margin-right: 4px; flex-shrink: 0; }
.p-p1 { background: #fecaca; color: #991b1b; } .p-p2 { background: #fef3c7; color: #b45309; } .p-p3 { background: #e5e7eb; color: #374151; }
.ai-flex-row { display: flex; gap: 24px; margin-bottom: 24px; }
.ai-footer { border-top: 1px solid #f3f4f6; padding-top: 16px; font-size: 12px; color: #9ca3af; text-align: right; }
@media (max-width: 768px) { .dashboard-page { padding: 16px; } .page-header { flex-direction: column; } .cards { grid-template-columns: 1fr; } .top-nav { flex-direction: column; gap: 12px; } .ai-toolbar { flex-direction: column; align-items: flex-start; } .ai-flex-row { flex-direction: column; } }
</style>