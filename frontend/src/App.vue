<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch, nextTick } from 'vue'
import { http } from './api/http'
import TracePanel from './TracePanel.vue'
import RulesPanel from './RulesPanel.vue'

// ================= 全局 =================
const activeTab = ref('dashboard')
const loading = ref(true)
const traceRef = ref(null)

// ================= 看板 =================
const dashboardData = ref({
  totalOutput: 0, passRate: 0, defectRate: 0, grades: [], results: []
})
const summaryError = ref('')
const chartError = ref('')

const expandedPanel = ref('')

const selectedBatch = ref('')
const batchOptions = ref([])

const dailyItems = ref([])
const dailyLoading = ref(false)
const dailyError = ref('')
const dailyLoaded = ref(false)
const trendChartRef = ref(null)
let trendChart = null
let trendResizeObserver = null

const cabinets = ref([])
const cabinetsLoading = ref(false)
const cabinetsError = ref('')
const cabinetsLoaded = ref(false)

const defectItems = ref([])
const defectLoading = ref(false)
const defectError = ref('')
const defectLoaded = ref(false)

const tableLoading = ref(false)
const tableError = ref('')
const tableLoaded = ref(false)
const tableMinHeight = 380
const currentPage = ref(1)
const pageSize = ref(20)
const totalItems = ref(0)
const totalPages = ref(0)
const selectedGrade = ref('')
const cellCodeSearch = ref('')

const lastGoodGrade = ref('')
const lastGoodSearch = ref('')

const lastGoodPage = ref(1)
const lastGoodPageSize = ref(20)

let tableRequestId = 0

// ================= 工单 =================
const ordersData = ref([])
const ordersLoading = ref(false)
const ordersError = ref('')
const modelOptions = ref([])
const showOrderForm = ref(false)
const orderSubmitting = ref(false)
const orderActionLoading = ref('')
const orderActionMsg = ref('')
const orderActionError = ref('')
const orderForm = ref({
  order_no: '', batch_no: 'BATCH-DEMO-002', model_id: 'MODEL-NCM-12B', target_quantity: 100,
})

// ================= AI =================
const aiUser = ref(localStorage.getItem('userId') || 'USER-001')
const aiScope = ref('batch')
const aiBatchNo = ref('BATCH-DEMO-001')
const aiLoading = ref(false)
const aiErrorMsg = ref('')
const aiErrorSource = ref('')
const aiReport = ref(null)

const aiHistory = ref([])
const aiHistoryLoading = ref(false)
const aiHistoryPage = ref(1)
const aiHistoryPageSize = ref(10)
const aiHistoryTotal = ref(0)
const aiHistoryPages = ref(0)
const showAiHistory = ref(false)

const aiStatus = ref(null)
const expandedFindingId = ref(null)
const expandedAiCard = ref('')

// ================= 工具 =================
function toFriendlyError(error) {
  if (!error) return '获取数据失败'
  const msg = error.message || ''
  if (error.code === 4004) return msg || '数据不存在'
  if (error.code === 5030 || error.code === 5031 || msg.includes('503')) return '服务暂时不可用，请稍后重试'
  if (error.code === 'ECONNABORTED' || msg.includes('timeout') || msg.includes('超时')) return '请求超时，请稍后重试'
  if (msg.includes('Network Error')) return '无法连接到后端服务，请确认后端已启动'
  return msg || '获取数据失败'
}

function formatDateTime(iso) {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString('zh-CN', { hour12: false })
}

function formatPercent(v) {
  if (v === null || typeof v !== 'number' || !Number.isFinite(v)) return '—'
  return v.toFixed(2) + '%'
}

const integerFormatter = new Intl.NumberFormat('zh-CN')

function scrollToTop() {
  window.scrollTo({ top: 0, behavior: 'smooth' })
}

function scrollToOverview() {
  document.getElementById('overview')?.scrollIntoView({ behavior: 'smooth' })
}

function handleNavClick(tab) {
  activeTab.value = tab
  scrollToTop()
}

// ================= 看板逻辑 =================
const dailySummary = computed(() => {
  if (!dailyItems.value.length) return null
  const byDate = new Map()
  for (const row of dailyItems.value) {
    const d = row.inspect_date
    if (!byDate.has(d)) byDate.set(d, { qty: 0, qualified: 0 })
    const agg = byDate.get(d)
    agg.qty += row.qty || 0
    agg.qualified += row.qualified_qty || 0
  }
  const dates = [...byDate.keys()].sort()
  if (!dates.length) return null
  const last = dates[dates.length - 1]
  const agg = byDate.get(last)
  const defectRate = agg.qty > 0 ? Number((((agg.qty - agg.qualified) / agg.qty) * 100).toFixed(2)) : 0
  return { date: last, qty: agg.qty, defectRate, days: dates.length }
})

const cabinetsSummary = computed(() => {
  const total = cabinets.value.reduce((s, c) => s + (c.total_channels || 0), 0)
  const active = cabinets.value.reduce((s, c) => s + (c.active_channels || 0), 0)
  return { count: cabinets.value.length, total, active }
})

async function fetchSummary() {
  summaryError.value = ''
  chartError.value = ''
  try {
    const params = {}
    if (selectedBatch.value) params.batch_no = selectedBatch.value
    const summary = await http.get('/dashboard/summary', { params })
    const dist = summary.grade_distribution || {}
    dashboardData.value.totalOutput = summary.inspected_count || 0
    dashboardData.value.passRate = summary.qualified_rate_pct || 0
    dashboardData.value.defectRate = summary.defect_rate_pct || 0
    dashboardData.value.grades = [
      { name: 'A级', value: dist.A || 0 },
      { name: 'B级', value: dist.B || 0 },
      { name: 'C级', value: dist.C || 0 },
      { name: '报废', value: dist.REJECT || 0 },
    ]
  } catch (error) {
    summaryError.value = toFriendlyError(error)
    chartError.value = summaryError.value
  }
}

async function fetchTable() {
  const reqId = ++tableRequestId
  tableLoading.value = true
  tableError.value = ''
  try {
    const params = { page: currentPage.value, page_size: pageSize.value, is_final: true }
    if (selectedGrade.value) params.allocated_grade = selectedGrade.value
    if (selectedBatch.value) params.batch_no = selectedBatch.value
    if (cellCodeSearch.value.trim()) params.cell_code = cellCodeSearch.value.trim()

    const inspections = await http.get('/inspections', { params })
    if (reqId !== tableRequestId) return

    totalItems.value = inspections.total || 0
    totalPages.value = inspections.pages || 0
    dashboardData.value.results = (inspections.items || []).map(item => ({
      cellCode: item.cell_code,
      batchNo: item.batch_no,
      modelId: item.model_id,
      capacity: (item.actual_capacity * 1000).toFixed(1),
      resistance: item.acir_value,
      disposal: item.disposal_action,
      inspectedTime: item.inspected_time,
      grade: item.allocated_grade === 'REJECT' ? '报废'
        : item.allocated_grade === 'C' ? 'C级（降级）' : item.allocated_grade + '级',
    }))

    lastGoodGrade.value = selectedGrade.value
    lastGoodSearch.value = cellCodeSearch.value
    lastGoodPage.value = currentPage.value
    lastGoodPageSize.value = pageSize.value
    tableLoaded.value = true
  } catch (error) {
    if (reqId !== tableRequestId) return

    // R8：失败回退到上次成功的筛选/搜索/分页条件；保留上次表格数据
    if (selectedGrade.value !== lastGoodGrade.value) selectedGrade.value = lastGoodGrade.value
    if (cellCodeSearch.value !== lastGoodSearch.value) cellCodeSearch.value = lastGoodSearch.value
    if (currentPage.value !== lastGoodPage.value) currentPage.value = lastGoodPage.value
    if (pageSize.value !== lastGoodPageSize.value) pageSize.value = lastGoodPageSize.value

    tableError.value = toFriendlyError(error)
  } finally {
    if (reqId === tableRequestId) tableLoading.value = false
  }
}


async function fetchCabinets() {
  cabinetsLoading.value = true
  cabinetsError.value = ''
  try {
    const res = await http.get('/dashboard/cabinets')
    cabinets.value = res.items || []
    cabinetsLoaded.value = true
  } catch (error) {
    cabinetsError.value = toFriendlyError(error)
  } finally {
    cabinetsLoading.value = false
  }
}

async function fetchDaily() {
  dailyLoading.value = true
  dailyError.value = ''
  try {
    const res = await http.get('/dashboard/daily', { params: { limit: 60 } })
    dailyItems.value = res.items || []
    dailyLoaded.value = true
  } catch (error) {
    dailyError.value = toFriendlyError(error)
  } finally {
    dailyLoading.value = false
  }
}

async function fetchDefects() {
  defectLoading.value = true
  defectError.value = ''
  try {
    const res = await http.get('/dashboard/defect-list', { params: { limit: 50 } })
    defectItems.value = res.items || []
    defectLoaded.value = true
  } catch (error) {
    defectError.value = toFriendlyError(error)
  } finally {
    defectLoading.value = false
  }
}

async function loadBatchOptions() {
  try {
    const res = await http.get('/batches', { params: { page: 1, page_size: 100 } })
    batchOptions.value = res.items || []
  } catch {}
}

function isExpanded(name) {
  return expandedPanel.value === name
}

async function togglePanel(name) {
  if (expandedPanel.value === name) {
    expandedPanel.value = ''
    if (name === 'daily') {
      if (trendChart) { trendChart.dispose(); trendChart = null }
      if (trendResizeObserver) { trendResizeObserver.disconnect(); trendResizeObserver = null }
    }
    return
  }
  expandedPanel.value = name
  await handlePanelExpand(name)
}

async function handlePanelExpand(name) {
  if (name === 'daily') {
    if (!dailyLoaded.value) await fetchDaily()
    await nextTick()
    setTimeout(() => renderTrendChart(), 120)
  } else if (name === 'cabinets') {
    if (!cabinetsLoaded.value) await fetchCabinets()
  } else if (name === 'defects') {
    if (!defectLoaded.value) await fetchDefects()
  } else if (name === 'results') {
    if (!tableLoaded.value) await fetchTable()
  }
}

async function handleBatchChange() {
  currentPage.value = 1
  await Promise.all([fetchSummary(), fetchDaily(), fetchCabinets(), fetchDefects(), fetchTable()])
  nextTick(() => {
    setTimeout(() => {
      renderChart()
      if (isExpanded('daily')) renderTrendChart()
    }, 100)
  })
}

async function changePage(delta) {
  if (tableLoading.value) return
  const next = currentPage.value + delta
  if (next >= 1 && next <= totalPages.value) {
    currentPage.value = next
    await fetchTable()
  }
}

async function handleGradeChange() {
  if (tableLoading.value) return
  currentPage.value = 1
  await fetchTable()
}

async function handlePageSizeChange() {
  currentPage.value = 1
  await fetchTable()
}

async function handleSearch() {
  currentPage.value = 1
  await fetchTable()
}

async function goTrace(cellCode) {
  activeTab.value = 'trace'
  window.scrollTo({ top: 0, behavior: 'smooth' })
  await nextTick()
  traceRef.value?.searchByCode(cellCode)
}

// ================= 工单 =================
async function fetchOrdersData() {
  ordersLoading.value = true
  ordersError.value = ''
  orderActionMsg.value = ''
  orderActionError.value = ''
  try {
    const res = await http.get('/orders', { params: { page: 1, page_size: 50 } })
    const items = res.items || []
    items.sort((a, b) => String(a.order_no).localeCompare(String(b.order_no)))
    ordersData.value = items
  } catch (error) {
    ordersError.value = error?.message || '工单加载失败，请点击刷新重试'
  } finally {
    ordersLoading.value = false
  }
}

async function fetchOrderFormOptions() {
  try {
    const res = await http.get('/models', { params: { page: 1, page_size: 100 } })
    modelOptions.value = res.items || []
  } catch {}
}

function handleOrderBatchChange() {
  const batch = batchOptions.value.find(b => b.batch_no === orderForm.value.batch_no)
  if (batch?.model_id) orderForm.value.model_id = batch.model_id
}

async function createOrder() {
  orderSubmitting.value = true
  orderActionMsg.value = ''
  orderActionError.value = ''
  try {
    const body = {
      order_no: orderForm.value.order_no.trim(),
      batch_no: orderForm.value.batch_no,
      model_id: orderForm.value.model_id,
      target_quantity: Number(orderForm.value.target_quantity),
    }
    await http.post('/orders', body)
    orderActionMsg.value = `工单 ${body.order_no} 创建成功`
    showOrderForm.value = false
    await fetchOrdersData()
  } catch (error) {
    orderActionError.value = error?.message || '新建工单失败'
  } finally {
    orderSubmitting.value = false
  }
}

async function orderTransition(order, action) {
  const map = {
    release: { path: 'release', label: '下达' },
    start: { path: 'start', label: '开工' },
    finish: { path: 'finish', label: '完工' },
  }
  const cfg = map[action]
  if (!cfg) return
  orderActionLoading.value = `${order.order_id}-${action}`
  orderActionMsg.value = ''
  orderActionError.value = ''
  try {
    await http.post(`/orders/${order.order_id}/${cfg.path}`)
    orderActionMsg.value = `工单 ${order.order_no} ${cfg.label}成功`
    await fetchOrdersData()
  } catch (error) {
    orderActionError.value = error?.message || `${cfg.label}失败`
  } finally {
    orderActionLoading.value = ''
  }
}

function getOrderStatusText(status) {
  return { CREATED: '已创建', RELEASED: '已下达', PROD: '生产中', DONE: '已完成' }[status] || status
}

function getOrderStatusColor(status) {
  return { CREATED: '#6e6e73', RELEASED: '#1d1d1f', PROD: '#d97706', DONE: '#10b981' }[status] || '#6e6e73'
}

// ================= AI =================
function getAiTotalMs(t) {
  if (!t) return 0
  return (t.total && t.total > 0) ? t.total : (t.collect || 0) + (t.llm || 0)
}

async function fetchAiStatus() {
  try {
    aiStatus.value = await http.get('/ai/status')
  } catch {
    aiStatus.value = null
  }
}

async function fetchLatestAiReport() {
  aiLoading.value = true
  aiErrorMsg.value = ''
  aiErrorSource.value = ''
  try {
    const params = aiScope.value === 'batch'
      ? { scope: 'batch', batch_no: aiBatchNo.value }
      : { scope: 'global' }
    aiReport.value = await http.get('/ai/quality-report/latest', { params })
  } catch (error) {
    aiReport.value = null
    if (error.code === 4004 || (error.message || '').includes('尚未生成')) {
      aiErrorMsg.value = ''
    } else {
      aiErrorSource.value = 'latest'
      aiErrorMsg.value = error.message || '读取最近简报失败'
    }
  } finally {
    aiLoading.value = false
  }
}

async function generateAiReport(forceRefresh = false) {
  aiLoading.value = true
  aiErrorMsg.value = ''
  aiErrorSource.value = ''
  try {
    const body = { scope: aiScope.value, include_suggestions: true, force_refresh: forceRefresh, allow_fallback: true }
    if (aiScope.value === 'batch') body.batch_no = aiBatchNo.value
    aiReport.value = await http.post('/ai/quality-report', body, {
      timeout: 45000, headers: { 'X-User-Id': aiUser.value },
    })
  } catch (error) {
    aiErrorSource.value = 'generate'
    aiErrorMsg.value = error.message || '生成简报失败'
  } finally {
    aiLoading.value = false
  }
}

async function loadAiHistory(page = 1) {
  aiHistoryLoading.value = true
  aiHistoryPage.value = page
  try {
    const params = { page, page_size: aiHistoryPageSize.value }
    if (aiScope.value === 'batch' && aiBatchNo.value) params.batch_no = aiBatchNo.value
    const res = await http.get('/ai/quality-report', { params })
    aiHistory.value = res.items || []
    aiHistoryTotal.value = res.total || 0
    aiHistoryPages.value = res.pages || 0
  } catch {
    aiHistory.value = []
    aiHistoryTotal.value = 0
    aiHistoryPages.value = 0
  } finally {
    aiHistoryLoading.value = false
  }
}

async function loadAiBriefById(id) {
  aiLoading.value = true
  aiErrorMsg.value = ''
  try {
    aiReport.value = await http.get(`/ai/quality-report/${id}`)
  } catch (error) {
    aiErrorMsg.value = error.message || '读取历史简报失败'
  } finally {
    aiLoading.value = false
  }
}

function formatSeverity(s) {
  return { high: '高', medium: '中', low: '低', info: '信息' }[s] || s
}

function getSeverityColor(s) {
  return {
    high: '#dc2626',
    medium: '#d97706',
    low: '#10b981',
    info: '#6e6e73',
  }[s] || '#6e6e73'
}

function toggleFinding(id) {
  expandedFindingId.value = expandedFindingId.value === id ? null : id
}

function isAiExpanded(name) {
  return expandedAiCard.value === name
}

function toggleAiCard(name) {
  expandedAiCard.value = expandedAiCard.value === name ? '' : name
}

watch(aiUser, v => localStorage.setItem('userId', v))

watch([aiScope, aiBatchNo], () => {
  aiReport.value = null
  aiErrorMsg.value = ''
  expandedAiCard.value = ''
  if (activeTab.value === 'ai') {
    fetchLatestAiReport()
    if (showAiHistory.value) loadAiHistory(1)
  }
})

watch(() => aiReport.value?.brief_id, () => {
  expandedAiCard.value = ''
})

watch(activeTab, newVal => {
  if (newVal === 'orders') {
    fetchOrdersData()
    if (batchOptions.value.length === 0) loadBatchOptions()
    if (modelOptions.value.length === 0) fetchOrderFormOptions()
  } else if (newVal === 'ai') {
    fetchAiStatus()
    if (!aiReport.value) fetchLatestAiReport()
  } else if (newVal === 'dashboard') {
    nextTick(() => {
      setTimeout(() => {
        renderChart()
        if (isExpanded('daily')) renderTrendChart()
      }, 100)
    })
  }
})

// ================= ECharts =================
async function loadECharts() {
  const [core, charts, components, renderers] = await Promise.all([
    import('echarts/core'),
    import('echarts/charts'),
    import('echarts/components'),
    import('echarts/renderers'),
  ])
  core.use([
    charts.PieChart,
    charts.LineChart,
    components.TooltipComponent,
    components.LegendComponent,
    components.GridComponent,
    renderers.CanvasRenderer,
  ])
  return core
}

const gradeColors = {
  'A级': '#10b981',
  'B级': '#3b82f6',
  'C级': '#f59e0b',
  'C级（降级）': '#f59e0b',
  '废品': '#ef4444',
  '报废': '#ef4444',
}
const chartRef = ref(null)
let chart = null
let resizeObserver = null

const hasChartData = computed(() => dashboardData.value.grades.some(g => g.value > 0))
function getGradeColor(grade) { return gradeColors[grade] ?? '#6e6e73' }

async function renderChart() {
  if (!chartRef.value) return
  const core = await loadECharts()
  if (chart) chart.dispose()
  chart = core.init(chartRef.value)
  chart.setOption({
    tooltip: {
      trigger: 'item',
      formatter: '{b}<br/>{c} 个（{d}%）',
      backgroundColor: '#ffffff',
      borderColor: '#e5e5ea',
      textStyle: { color: '#1d1d1f', fontSize: 13 },
    },
    legend: {
      type: 'scroll', bottom: 0, left: 'center', itemWidth: 10, itemHeight: 10,
      textStyle: { color: '#6e6e73', fontSize: 12 },
    },
    series: [{
      id: 'grade-distribution', type: 'pie', radius: ['46%', '70%'], center: ['50%', '44%'],
      label: { show: false },
      emphasis: {
        label: { show: true, formatter: '{b}\n{d}%', fontSize: 14, color: '#1d1d1f', fontWeight: 600 },
      },
      itemStyle: { borderColor: '#ffffff', borderWidth: 3 },
      data: dashboardData.value.grades.map(item => ({
        name: item.name, value: item.value, itemStyle: { color: getGradeColor(item.name) },
      })),
    }],
  })
  if (typeof ResizeObserver !== 'undefined' && !resizeObserver) {
    resizeObserver = new ResizeObserver(() => chart?.resize())
    resizeObserver.observe(chartRef.value)
  }
}

async function renderTrendChart() {
  if (!trendChartRef.value) return
  if (!dailyItems.value.length) return
  const core = await loadECharts()

  const byDate = new Map()
  for (const row of dailyItems.value) {
    const d = row.inspect_date
    if (!byDate.has(d)) byDate.set(d, { qty: 0, qualified: 0 })
    const agg = byDate.get(d)
    agg.qty += row.qty || 0
    agg.qualified += row.qualified_qty || 0
  }
  const dates = [...byDate.keys()].sort()
  const qtySeries = dates.map(d => byDate.get(d).qty)
  const defectRateSeries = dates.map(d => {
    const { qty, qualified } = byDate.get(d)
    return qty > 0 ? Number((((qty - qualified) / qty) * 100).toFixed(2)) : 0
  })

  if (trendChart) trendChart.dispose()
  trendChart = core.init(trendChartRef.value)
  trendChart.setOption({
    tooltip: {
      trigger: 'axis',
      backgroundColor: '#ffffff',
      borderColor: '#e5e5ea',
      textStyle: { color: '#1d1d1f', fontSize: 12 },
    },
    legend: { bottom: 0, textStyle: { color: '#6e6e73', fontSize: 12 } },
    grid: { top: 40, left: 56, right: 64, bottom: 56 },
    xAxis: {
      type: 'category', data: dates,
      axisLine: { lineStyle: { color: '#d2d2d7' } },
      axisLabel: { color: '#6e6e73', fontSize: 11 },
    },
    yAxis: [
      {
        type: 'value', name: '产量',
        nameTextStyle: { color: '#6e6e73', fontSize: 11 },
        axisLine: { lineStyle: { color: '#d2d2d7' } },
        axisLabel: { color: '#6e6e73', fontSize: 11 },
        splitLine: { lineStyle: { color: '#e5e5ea' } },
      },
      {
        type: 'value', name: '不良率 %',
        nameTextStyle: { color: '#6e6e73', fontSize: 11 },
        axisLine: { lineStyle: { color: '#d2d2d7' } },
        axisLabel: { color: '#6e6e73', fontSize: 11 },
        splitLine: { show: false },
      },
    ],
    series: [
      {
        name: '日产量', type: 'line', smooth: true, symbol: 'circle', symbolSize: 5,
        data: qtySeries, lineStyle: { color: '#1d1d1f', width: 2 }, itemStyle: { color: '#1d1d1f' },
      },
      {
        name: '不良率 (%)', type: 'line', yAxisIndex: 1, smooth: true, symbol: 'circle', symbolSize: 5,
        data: defectRateSeries, lineStyle: { color: '#f59e0b', width: 2 }, itemStyle: { color: '#f59e0b' },
      },
    ],
  })
  if (typeof ResizeObserver !== 'undefined' && !trendResizeObserver && trendChartRef.value) {
    trendResizeObserver = new ResizeObserver(() => trendChart?.resize())
    trendResizeObserver.observe(trendChartRef.value)
  }
}

onMounted(async () => {
  await loadBatchOptions()
  await Promise.all([fetchSummary(), fetchDaily(), fetchCabinets(), fetchDefects(), fetchTable()])
  loading.value = false
  await nextTick()
  setTimeout(() => renderChart(), 100)
})

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  if (trendResizeObserver) trendResizeObserver.disconnect()
  chart?.dispose()
  if (trendChart) trendChart.dispose()
  chart = null
  trendChart = null
})
</script>

<template>
  <main class="app">
    <header class="topbar">
      <nav class="nav">
        <button :class="['nav-btn', { active: activeTab === 'dashboard' }]" @click="handleNavClick('dashboard')">生产总览</button>
        <button :class="['nav-btn', { active: activeTab === 'orders' }]" @click="handleNavClick('orders')">工单管理</button>
        <button :class="['nav-btn', { active: activeTab === 'trace' }]" @click="handleNavClick('trace')">电芯追溯</button>
        <button :class="['nav-btn', { active: activeTab === 'rules' }]" @click="handleNavClick('rules')">型号与规则</button>
        <button :class="['nav-btn', { active: activeTab === 'ai' }]" @click="handleNavClick('ai')">AI 质量简报</button>
      </nav>
    </header>

    <!-- ================= 首页 Hero + 生产总览 ================= -->
    <div v-show="activeTab === 'dashboard'">
      

      <div id="overview" class="content overview-content">
        <div v-if="loading" class="center-state" role="status">
          <div class="spinner"></div><p>正在加载数据</p>
        </div>
        <div v-else class="stack">
          <div class="card toolbar-card">
            <div class="toolbar">
              <div class="inline wrap">
                <label class="field-label">批次</label>
                <select v-model="selectedBatch" class="select" @change="handleBatchChange">
                  <option value="">全部批次</option>
                  <option v-for="b in batchOptions" :key="b.batch_no" :value="b.batch_no">{{ b.batch_no }}</option>
                </select>
                <span class="muted">批次筛选影响当前总览数据</span>
              </div>
              <button class="btn" @click="fetchSummary().then(() => nextTick(() => setTimeout(() => renderChart(), 80)))">刷新</button>
            </div>
          </div>

          <!-- 上方大框：左标题、中饼图、右三个数据 -->
          <div class="card overview-hero">
            <div class="overview-title">
  <h2 class="overview-brand">电池 MES</h2>
  <p class="overview-sub">质检系统</p>
  <p class="overview-desc">
    面向电芯化成分容与分选质检的一体化平台。<br />
    覆盖生产总览、工单流转、电芯追溯与 AI 质量诊断。
  </p>
</div>

            <div class="overview-chart">
              <div v-if="chartError" class="chart-error" role="alert">
                <p class="error-text">{{ chartError }}</p>
                <button class="btn small" @click="fetchSummary">重试</button>
              </div>
              <div v-else class="chart-wrap">
                <div ref="chartRef" class="chart"></div>
                <div v-if="!hasChartData" class="empty">暂无统计数据</div>
              </div>
            </div>

            <div class="overview-kpis">
              <div class="kpi-item">
                <div class="label">已检测电芯数</div>
                <div class="value">{{ integerFormatter.format(dashboardData.totalOutput) }}</div>
              </div>
              <div class="kpi-item">
                <div class="label">合格率（A / B 档）</div>
                <div class="value">{{ formatPercent(dashboardData.passRate) }}</div>
              </div>
              <div class="kpi-item">
                <div class="label">不良率（降级 + 报废）</div>
                <div class="value">{{ formatPercent(dashboardData.defectRate) }}</div>
              </div>
            </div>
          </div>

          <!-- 下方错落缩略卡片 -->
          <div class="overview-blocks">
            <!-- 日趋势 -->
            <div class="card block-card span-7" :class="{ expanded: isExpanded('daily') }">
              <button class="block-head" :aria-expanded="isExpanded('daily')" aria-label="展开或收起日产量与不良率趋势" @click="togglePanel('daily')">
                <span class="block-title">日产量与不良率趋势</span>
                <span class="block-toggle">{{ isExpanded('daily') ? '收起' : '展开' }}</span>
              </button>
              <div v-if="!isExpanded('daily')" class="block-preview" @click="togglePanel('daily')">
                <div v-if="dailySummary" class="preview-metrics">
                  <span class="muted">{{ dailySummary.date }}</span>
                  <strong>{{ dailySummary.qty }}</strong>
                  <span class="muted">颗 · 不良率 {{ dailySummary.defectRate }}% · 近 {{ dailySummary.days }} 天</span>
                </div>
                <div v-else class="muted">暂无趋势数据</div>
                <div class="muted preview-hint">点击展开查看完整趋势</div>
              </div>
              <div v-else class="block-body">
                <div v-if="dailyLoading" class="center-state small" role="status">
                  <div class="spinner"></div><p>加载日趋势</p>
                </div>
                <div v-else-if="dailyError" class="center-state small" role="alert">
                  <p class="error-text">{{ dailyError }}</p>
                  <button class="btn small" @click="handlePanelExpand('daily')">重试</button>
                </div>
                <div v-else-if="dailyItems.length === 0" class="empty-cell">暂无趋势数据</div>
                <div v-else class="trend-chart-wrap">
                  <div ref="trendChartRef" class="trend-chart"></div>
                </div>
              </div>
            </div>

            <!-- 机柜 -->
            <div class="card block-card span-5" :class="{ expanded: isExpanded('cabinets') }">
              <button class="block-head" :aria-expanded="isExpanded('cabinets')" aria-label="展开或收起机柜通道状态" @click="togglePanel('cabinets')">
                <span class="block-title">机柜通道状态</span>
                <span class="block-toggle">{{ isExpanded('cabinets') ? '收起' : '展开' }}</span>
              </button>
              <div v-if="!isExpanded('cabinets')" class="block-preview" @click="togglePanel('cabinets')">
                <div class="preview-row"><span>机柜数</span><strong>{{ cabinetsSummary.count }}</strong></div>
                <div class="preview-row"><span>总通道</span><strong>{{ cabinetsSummary.total }}</strong></div>
                <div class="preview-row"><span>有效通道</span><strong>{{ cabinetsSummary.active }}</strong></div>
                <div class="muted preview-hint">点击展开查看机柜明细</div>
              </div>
              <div v-else class="block-body">
                <div v-if="cabinetsLoading" class="center-state small" role="status">
                  <div class="spinner"></div><p>加载机柜</p>
                </div>
                <div v-else-if="cabinetsError" class="center-state small" role="alert">
                  <p class="error-text">{{ cabinetsError }}</p>
                  <button class="btn small" @click="handlePanelExpand('cabinets')">重试</button>
                </div>
                <div v-else class="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th scope="col">机柜编号</th><th scope="col">类型</th>
                        <th scope="col" class="right">总通道</th><th scope="col" class="right">有效通道</th>
                        <th scope="col" class="right">测试次数</th><th scope="col" class="right">通道平均负载</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr v-for="c in cabinets" :key="c.cabinet_id || c.cabinet_code">
                        <td class="mono">{{ c.cabinet_code }}</td>
                        <td>{{ c.cabinet_type || '—' }}</td>
                        <td class="right">{{ c.total_channels }}</td>
                        <td class="right">{{ c.active_channels }}</td>
                        <td class="right">{{ c.test_times }}</td>
                        <td class="right">{{ c.avg_loads_per_channel }}</td>
                      </tr>
                      <tr v-if="cabinets.length === 0"><td colspan="6" class="empty-cell">暂无数据</td></tr>
                    </tbody>
                  </table>
                </div>
              </div>
            </div>

            <!-- 不良清单 -->
            <div class="card block-card span-5" :class="{ expanded: isExpanded('defects') }">
              <button class="block-head" :aria-expanded="isExpanded('defects')" aria-label="展开或收起不良清单" @click="togglePanel('defects')">
                <span class="block-title">不良清单</span>
                <span class="block-toggle">{{ isExpanded('defects') ? '收起' : '展开' }}</span>
              </button>
              <div v-if="!isExpanded('defects')" class="block-preview" @click="togglePanel('defects')">
                <div class="preview-row"><span>不良记录</span><strong>{{ defectItems.length }}</strong></div>
                <ul v-if="defectItems.length" class="preview-list">
                  <li v-for="(d, idx) in defectItems.slice(0, 2)" :key="d.cell_code || idx">
                    <span class="mono">{{ d.cell_code }}</span>
                    <span class="tag">{{ d.allocated_grade }}</span>
                  </li>
                </ul>
                <div v-else class="muted">暂无不良记录</div>
                <div class="muted preview-hint">点击展开查看完整不良清单</div>
              </div>
              <div v-else class="block-body">
                <div v-if="defectLoading" class="center-state small" role="status">
                  <div class="spinner"></div><p>加载不良清单</p>
                </div>
                <div v-else-if="defectError" class="center-state small" role="alert">
                  <p class="error-text">{{ defectError }}</p>
                  <button class="btn small" @click="handlePanelExpand('defects')">重试</button>
                </div>
                <div v-else-if="defectItems.length === 0" class="empty-cell">暂无不良记录</div>
                <div v-else class="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th scope="col">电芯条码</th><th scope="col">批次</th><th scope="col">工单</th>
                        <th scope="col">档位</th><th scope="col">处置</th>
                        <th scope="col" class="right">容量(Ah)</th>
                        <th scope="col">检测时间</th><th scope="col">操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr v-for="(d, idx) in defectItems" :key="d.cell_code || idx">
                        <td class="mono">{{ d.cell_code }}</td>
                        <td>{{ d.batch_no }}</td>
                        <td>{{ d.order_no }}</td>
                        <td><span class="tag">{{ d.allocated_grade }}</span></td>
                        <td>{{ d.disposal_action }}</td>
                        <td class="right">{{ d.actual_capacity }}</td>
                        <td>{{ formatDateTime(d.inspected_time) }}</td>
                        <td><button class="btn small" @click="goTrace(d.cell_code)">追溯</button></td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </div>
            </div>

            <!-- 分选明细 -->
            <div class="card block-card span-7" :class="{ expanded: isExpanded('results') }">
              <button class="block-head" :aria-expanded="isExpanded('results')" aria-label="展开或收起分选结果明细" @click="togglePanel('results')">
                <span class="block-title">分选结果明细</span>
                <span class="block-toggle">{{ isExpanded('results') ? '收起' : '展开' }}</span>
              </button>
              <div v-if="!isExpanded('results')" class="block-preview" @click="togglePanel('results')">
                <div class="preview-row"><span>总记录</span><strong>{{ totalItems }}</strong></div>
                <ul v-if="dashboardData.results.length" class="preview-list">
                  <li v-for="row in dashboardData.results.slice(0, 2)" :key="row.cellCode">
                    <span class="mono">{{ row.cellCode }}</span>
                    <span class="grade" :style="{ color: getGradeColor(row.grade) }">{{ row.grade }}</span>
                  </li>
                </ul>
                <div v-else class="muted">暂无明细数据</div>
                <div class="muted preview-hint">点击展开查看分选明细</div>
              </div>
              <div v-else class="block-body">
                <div class="inline wrap" style="margin-bottom: 16px">
                  <input
                    v-model="cellCodeSearch"
                    class="input"
                    placeholder="按条码搜索"
                    style="width: 220px"
                    @keyup.enter="handleSearch"
                  />
                  <select v-model="selectedGrade" class="select" @change="handleGradeChange">
                    <option value="">全部档位</option>
                    <option value="A">A级</option>
                    <option value="B">B级</option>
                    <option value="C">C级（降级）</option>
                    <option value="REJECT">报废</option>
                  </select>
                  <select v-model.number="pageSize" class="select" @change="handlePageSizeChange">
                    <option :value="20">20 条/页</option>
                    <option :value="50">50 条/页</option>
                    <option :value="100">100 条/页</option>
                  </select>
                  <button class="btn small" @click="handleSearch">搜索</button>
                </div>

                <div v-if="tableError" class="center-state small" role="alert">
                  <p class="error-text">{{ tableError }}</p>
                  <button class="btn small" @click="fetchTable">重试</button>
                </div>
                <div v-else-if="tableLoading" class="table-loading" :style="{ minHeight: tableMinHeight + 'px' }" role="status">
                  <div class="spinner small"></div>
                  <span>正在加载第 {{ currentPage }} 页</span>
                </div>
                <template v-else>
                  <div class="table-wrap" :style="{ minHeight: tableMinHeight + 'px' }">
                    <table>
                      <thead>
                        <tr>
                          <th scope="col">电芯条码</th><th scope="col">批次</th><th scope="col">型号</th>
                          <th scope="col" class="right">容量（mAh）</th><th scope="col" class="right">内阻（mΩ）</th>
                          <th scope="col">分选结果</th><th scope="col">处置</th><th scope="col">检测时间</th>
                        </tr>
                      </thead>
                      <tbody>
                        <tr v-for="row in dashboardData.results" :key="row.cellCode">
                          <td class="mono">{{ row.cellCode }}</td>
                          <td>{{ row.batchNo }}</td>
                          <td>{{ row.modelId }}</td>
                          <td class="right">{{ row.capacity }}</td>
                          <td class="right">{{ row.resistance }}</td>
                          <td><span class="grade" :style="{ color: getGradeColor(row.grade) }">{{ row.grade }}</span></td>
                          <td>{{ row.disposal || '—' }}</td>
                          <td>{{ formatDateTime(row.inspectedTime) }}</td>
                        </tr>
                        <tr v-if="dashboardData.results.length === 0">
                          <td colspan="8" class="empty-cell">暂无数据</td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                  <div class="pager">
                    <span class="muted">第 {{ currentPage }} / {{ totalPages }} 页 · 共 {{ totalItems }} 条</span>
                    <div class="inline">
                      <button class="btn" :disabled="currentPage === 1 || tableLoading" @click="changePage(-1)">上一页</button>
                      <button class="btn" :disabled="currentPage === totalPages || tableLoading" @click="changePage(1)">下一页</button>
                    </div>
                  </div>
                </template>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- ================= 工单管理 ================= -->
    <section v-show="activeTab === 'orders'" class="content">
      <div class="page-head">
        <div><h1>生产工单</h1><p class="page-desc">监控工单状态与生命周期</p></div>
        <div class="inline">
          <button class="btn" @click="fetchOrdersData">刷新</button>
          <button class="btn primary" @click="showOrderForm = !showOrderForm">{{ showOrderForm ? '收起表单' : '新建工单' }}</button>
        </div>
      </div>

      <div v-if="showOrderForm" class="card form-card">
        <div class="form-grid">
          <div class="field"><label>工单号</label><input v-model="orderForm.order_no" class="input" placeholder="MO-UI-TEST-001" /></div>
          <div class="field"><label>批次</label>
            <select v-model="orderForm.batch_no" class="input" @change="handleOrderBatchChange">
              <option v-for="b in batchOptions" :key="b.batch_no" :value="b.batch_no">{{ b.batch_no }}</option>
            </select>
          </div>
          <div class="field"><label>型号</label>
            <select v-model="orderForm.model_id" class="input">
              <option v-for="m in modelOptions" :key="m.model_id" :value="m.model_id">{{ m.model_id }}</option>
            </select>
          </div>
          <div class="field"><label>计划数量</label><input v-model.number="orderForm.target_quantity" type="number" class="input" /></div>
          <div class="field field-action"><button class="btn primary" :disabled="orderSubmitting" @click="createOrder">{{ orderSubmitting ? '提交中' : '提交' }}</button></div>
        </div>
      </div>

      <p v-if="orderActionMsg" class="success-text">{{ orderActionMsg }}</p>
      <p v-if="orderActionError" class="error-text" style="margin-bottom: 12px" role="alert">{{ orderActionError }}</p>

      <div class="card order-card">
        <div v-if="ordersLoading" class="center-state small" role="status"><div class="spinner"></div><p>正在加载工单</p></div>
        <div v-else-if="ordersError" class="center-state small" role="alert">
          <p class="error-text">{{ ordersError }}</p>
          <button class="btn" @click="fetchOrdersData">刷新工单</button>
        </div>
        <div v-else class="order-list">
          <div class="order-header">
            <span>工单信息</span><span>计划 / 完成</span><span>状态</span><span>时间</span><span>操作</span>
          </div>
          <div v-for="order in ordersData" :key="order.order_id" class="order-row">
            <div class="order-main">
              <div class="mono order-no">{{ order.order_no }}</div>
              <div class="muted">{{ order.batch_no }} · {{ order.model_id }}</div>
            </div>
            <div class="order-numbers"><span>{{ order.target_quantity }}</span><span class="slash">/</span><span>{{ order.completed_quantity }}</span></div>
            <div>
              <span class="tag" :style="{ color: getOrderStatusColor(order.order_status), borderColor: getOrderStatusColor(order.order_status) }">
                {{ getOrderStatusText(order.order_status) }}
              </span>
            </div>
            <div class="order-times">
              <div>开工：{{ order.start_time ? formatDateTime(order.start_time) : '—' }}</div>
              <div>完工：{{ order.finish_time ? formatDateTime(order.finish_time) : '—' }}</div>
            </div>
            <div class="order-actions">
              <button class="btn small" :disabled="orderActionLoading !== ''" @click="orderTransition(order, 'release')">下达</button>
              <button class="btn small" :disabled="orderActionLoading !== ''" @click="orderTransition(order, 'start')">开工</button>
              <button class="btn small" :disabled="orderActionLoading !== ''" @click="orderTransition(order, 'finish')">完工</button>
            </div>
          </div>
          <div v-if="ordersData.length === 0" class="empty-cell">暂无工单</div>
        </div>
      </div>
    </section>

    <!-- ================= 电芯追溯 ================= -->
    <section v-show="activeTab === 'trace'" class="content">
      <div class="page-head"><div><h1>电芯追溯</h1><p class="page-desc">按条码查询生命周期、检测历史与充放电曲线</p></div></div>
      <TracePanel ref="traceRef" v-if="activeTab === 'trace'" />
    </section>

    <!-- ================= 型号与规则 ================= -->
    <section v-show="activeTab === 'rules'" class="content">
      <div class="page-head"><div><h1>型号与分选规则</h1><p class="page-desc">型号/规则的增删改查与批次重新分选</p></div></div>
      <RulesPanel v-if="activeTab === 'rules'" />
    </section>

    <!-- ================= AI 质量简报 ================= -->
    <section v-if="activeTab === 'ai'" class="content">
      <div class="page-head"><div><h1>AI 质量简报</h1><p class="page-desc">基于结构化质量数据的智能分析与操作建议</p></div></div>

      <div class="card toolbar-card">
        <div class="toolbar">
          <div class="inline wrap">
            <label class="field-label">范围</label>
            <select v-model="aiScope" class="select">
              <option value="batch">指定批次</option>
              <option value="global">全局</option>
            </select>
            <select v-if="aiScope === 'batch'" v-model="aiBatchNo" class="select">
  <option v-for="b in batchOptions" :key="b.batch_no" :value="b.batch_no">{{ b.batch_no }}</option>
  <option v-if="!batchOptions.some(b => b.batch_no === aiBatchNo)" :value="aiBatchNo">{{ aiBatchNo }}</option>
</select>
            <label class="field-label">当前用户</label>
            <select v-model="aiUser" class="select">
              <option value="USER-001">USER-001 管理员</option>
              <option value="USER-002">USER-002 质检员</option>
              <option value="USER-003">USER-003 班长</option>
            </select>
            <span v-if="aiStatus" class="tag">
              {{ aiStatus.mode === 'online' ? '模型在线' : '规则版' }}
            </span>
          </div>
          <div class="inline">
            <button class="btn" @click="showAiHistory = !showAiHistory; if (showAiHistory) loadAiHistory()">
              {{ showAiHistory ? '收起历史' : '历史简报' }}
            </button>
            <button class="btn primary" :disabled="aiLoading" @click="generateAiReport(false)">{{ aiLoading ? '生成中' : '生成简报' }}</button>
            <button class="btn" :disabled="aiLoading" @click="generateAiReport(true)">重新生成</button>
          </div>
        </div>
        <p class="muted" style="margin-top:10px">内容由大模型或规则引擎生成，仅供参考，不构成最终质量判定。</p>

        <div v-if="showAiHistory" class="ai-history">
  <div class="ai-history-head">
    <span class="muted">历史简报 · 共 {{ aiHistoryTotal }} 条</span>
    <div class="inline">
      <button
        class="btn small"
        :disabled="aiHistoryPage <= 1 || aiHistoryLoading"
        @click="loadAiHistory(aiHistoryPage - 1)"
      >上一页</button>
      <span class="muted">第 {{ aiHistoryPage }} / {{ aiHistoryPages || 1 }} 页</span>
      <button
        class="btn small"
        :disabled="aiHistoryPage >= aiHistoryPages || aiHistoryLoading"
        @click="loadAiHistory(aiHistoryPage + 1)"
      >下一页</button>
    </div>
  </div>

  <div v-if="aiHistoryLoading" class="center-state small" role="status">
    <div class="spinner"></div><p>加载历史</p>
  </div>
  <div v-else-if="aiHistory.length === 0" class="empty-cell">暂无历史简报</div>
  <div v-else class="history-list">
    <button v-for="h in aiHistory" :key="h.brief_id" class="history-item" @click="loadAiBriefById(h.brief_id)">
      <span class="tag">{{ h.status === 'OK' ? 'AI' : '规则' }}</span>
      <span class="mono">{{ h.brief_id }}</span>
      <span class="muted">{{ formatDateTime(h.generated_at) }}</span>
      <span class="history-summary">{{ h.summary }}</span>
    </button>
  </div>
</div>
      </div>

      <div v-if="aiLoading && !aiReport" class="center-state" role="status"><div class="spinner"></div><p>正在生成简报</p></div>
      <div v-else-if="aiErrorMsg" class="center-state" role="alert">
        <p class="error-text">{{ aiErrorMsg }}</p>
        <button class="btn primary" @click="aiErrorSource === 'generate' ? generateAiReport(false) : fetchLatestAiReport()">
          {{ aiErrorSource === 'generate' ? '重试生成' : '重试读取' }}
        </button>
      </div>
      <template v-else-if="aiReport">
        <div v-if="aiReport.status === 'NO_DATA'" class="card empty-panel">
  <h2>
    <span class="tag" style="margin-right: 8px; vertical-align: middle;">无数据</span>
    当前范围暂无检测数据
  </h2>
          <p class="muted">{{ aiReport.hint }}</p>
          <button v-if="aiScope === 'batch'" class="btn" @click="aiScope = 'global'">改用全局范围</button>
        </div>

        <div
  v-else
  class="ai-grid"
  :class="{ 'is-loading': aiLoading }"
  :key="aiReport.brief_id || aiReport.generated_at"
>
  <div v-if="aiLoading" class="ai-overlay">正在重新生成简报...</div>
          <!-- 总体评价 -->
          <div class="card ai-block span-7" :class="{ expanded: isAiExpanded('summary') }">
            <button class="block-head" :aria-expanded="isAiExpanded('summary')" aria-label="展开或收起总体评价" @click="toggleAiCard('summary')">
              <span class="block-title">总体评价</span>
              <span class="block-toggle">{{ isAiExpanded('summary') ? '收起' : '展开' }}</span>
            </button>
            <div v-if="!isAiExpanded('summary')" class="block-preview" @click="toggleAiCard('summary')">
              <p class="ai-preview-summary">{{ aiReport.narrative?.summary || '—' }}</p>
              <div class="muted preview-hint">
                {{ aiReport.status === 'OK' ? 'AI 生成' : '规则版' }} ·
                关键发现 {{ (aiReport.findings || []).length }} 条 ·
                操作建议 {{ (aiReport.narrative?.actions || []).length }} 条
              </div>
            </div>
            <div v-else class="block-body">
              <div class="card-head">
                <h2>总体评价</h2>
                <span class="tag">{{ aiReport.status === 'OK' ? 'AI 生成' + (aiReport.llm?.model ? ` (${aiReport.llm.model})` : '') : '规则版' }}</span>
              </div>
              <p class="summary">{{ aiReport.narrative?.summary || '—' }}</p>
              <div v-if="aiReport.status === 'OK' && aiReport.narrative?.key_findings?.length" class="block">
                <h3>模型关键结论</h3>
                <ul class="list">
                  <li v-for="(k, i) in aiReport.narrative.key_findings" :key="i">
                    <span class="tag">{{ k.finding_ref }}</span><span>{{ k.text }}</span>
                  </li>
                </ul>
              </div>
            </div>
          </div>

          <!-- 概况 -->
          <div class="card ai-block span-5" :class="{ expanded: isAiExpanded('overview') }">
            <button class="block-head" :aria-expanded="isAiExpanded('overview')" aria-label="展开或收起概况" @click="toggleAiCard('overview')">
              <span class="block-title">概况</span>
              <span class="block-toggle">{{ isAiExpanded('overview') ? '收起' : '展开' }}</span>
            </button>
            <div v-if="!isAiExpanded('overview')" class="block-preview" @click="toggleAiCard('overview')">
              <div class="preview-kpis">
                <div class="preview-kpi">
                  <span>合格率</span>
                  <strong>{{ formatPercent(aiReport.kpi?.qualified_rate_pct) }}</strong>
                </div>
                <div class="preview-kpi">
                  <span>不良率</span>
                  <strong>{{ formatPercent(aiReport.kpi?.defect_rate_pct) }}</strong>
                </div>
              </div>
              <div class="muted preview-hint">点击展开查看生成信息</div>
            </div>
            <div v-else class="block-body">
              <div class="card-head"><h3>概况</h3></div>
              <div class="kv"><span>合格率</span><strong>{{ formatPercent(aiReport.kpi?.qualified_rate_pct) }}</strong></div>
              <div class="kv"><span>不良率</span><strong>{{ formatPercent(aiReport.kpi?.defect_rate_pct) }}</strong></div>
              <div class="kv"><span>生成时间</span><span>{{ formatDateTime(aiReport.generated_at) }}</span></div>
              <div v-if="aiReport.cached" class="muted">命中缓存</div>
              <div v-if="aiReport.status === 'FALLBACK' && aiReport.llm?.error?.message" class="muted block-top">{{ aiReport.llm.error.message }}</div>
            </div>
          </div>

          <!-- 关键发现 -->
          <div class="card ai-block span-5" :class="{ expanded: isAiExpanded('findings') }">
            <button class="block-head" :aria-expanded="isAiExpanded('findings')" aria-label="展开或收起关键发现" @click="toggleAiCard('findings')">
              <span class="block-title">关键发现</span>
              <span class="block-toggle">{{ isAiExpanded('findings') ? '收起' : '展开' }}</span>
            </button>
            <div v-if="!isAiExpanded('findings')" class="block-preview" @click="toggleAiCard('findings')">
              <ul v-if="aiReport.findings?.length" class="preview-list">
                <li v-for="f in aiReport.findings.slice(0, 2)" :key="f.id">
                 <span
                   class="tag"
                   :style="{ color: getSeverityColor(f.severity), borderColor: getSeverityColor(f.severity) }"
                 >[{{ formatSeverity(f.severity) }}]</span>
                 <span>{{ f.title }}</span>
                </li>
              </ul>
              <div v-else class="muted">暂无关键发现</div>
              <div class="muted preview-hint">点击展开查看全部关键发现与证据</div>
            </div>
            <div v-else class="block-body">
              <div class="card-head"><h3>关键发现</h3></div>
              <ul v-if="aiReport.findings?.length" class="list">
                <li v-for="f in aiReport.findings" :key="f.id">
                  <button class="finding-toggle" @click="toggleFinding(f.id)">
  <span
    class="tag"
    :style="{ color: getSeverityColor(f.severity), borderColor: getSeverityColor(f.severity) }"
  >[{{ formatSeverity(f.severity) }}]</span>
  <span>{{ f.title }}</span>
</button>
                  <div v-if="expandedFindingId === f.id" class="finding-evidence">
                    <pre>{{ JSON.stringify(f.evidence || {}, null, 2) }}</pre>
                  </div>
                </li>
              </ul>
              <div v-else class="muted">暂无关键发现</div>
            </div>
          </div>

          <!-- 操作建议 -->
          <div class="card ai-block span-7" :class="{ expanded: isAiExpanded('actions') }">
            <button class="block-head" :aria-expanded="isAiExpanded('actions')" aria-label="展开或收起操作建议" @click="toggleAiCard('actions')">
              <span class="block-title">操作建议</span>
              <span class="block-toggle">{{ isAiExpanded('actions') ? '收起' : '展开' }}</span>
            </button>
            <div v-if="!isAiExpanded('actions')" class="block-preview" @click="toggleAiCard('actions')">
              <ul v-if="aiReport.narrative?.actions?.length" class="preview-list">
                <li v-for="(a, i) in aiReport.narrative.actions.slice(0, 2)" :key="i">
                  <span class="tag">{{ a.priority }}</span>
                  <span>【{{ a.target_role }}】{{ a.action }}</span>
                </li>
              </ul>
              <div v-else class="muted">暂无操作建议</div>
              <div class="muted preview-hint">点击展开查看全部操作建议</div>
            </div>
            <div v-else class="block-body">
              <div class="card-head"><h3>操作建议</h3></div>
              <ul v-if="aiReport.narrative?.actions?.length" class="list">
                <li v-for="(a, i) in aiReport.narrative.actions" :key="i">
                  <span class="tag">{{ a.priority }}</span><span>【{{ a.target_role }}】{{ a.action }}</span>
                </li>
              </ul>
              <div v-else class="muted">暂无操作建议</div>
            </div>
          </div>

          <!-- 可能原因 -->
          <div class="card ai-block span-6" :class="{ expanded: isAiExpanded('hypotheses') }">
            <button class="block-head" :aria-expanded="isAiExpanded('hypotheses')" aria-label="展开或收起可能原因" @click="toggleAiCard('hypotheses')">
              <span class="block-title">可能原因（假设）</span>
              <span class="block-toggle">{{ isAiExpanded('hypotheses') ? '收起' : '展开' }}</span>
            </button>
            <div v-if="!isAiExpanded('hypotheses')" class="block-preview" @click="toggleAiCard('hypotheses')">
              <div v-if="aiReport.narrative?.root_cause_hypotheses?.length" class="preview-text">
                {{ aiReport.narrative.root_cause_hypotheses[0].hypothesis }}
                <span class="tag">置信度 {{ aiReport.narrative.root_cause_hypotheses[0].confidence }}</span>
              </div>
              <div v-else class="muted">暂无</div>
              <div class="muted preview-hint">点击展开查看全部假设</div>
            </div>
            <div v-else class="block-body">
              <div class="card-head"><h3>可能原因（假设）</h3></div>
              <ul v-if="aiReport.narrative?.root_cause_hypotheses?.length" class="list">
                <li v-for="(h, i) in aiReport.narrative.root_cause_hypotheses" :key="i">
                  <span>{{ h.hypothesis }}</span><span class="tag">置信度 {{ h.confidence }}</span>
                </li>
              </ul>
              <div v-else class="muted">暂无</div>
            </div>
          </div>

          <!-- 风险与数据缺口 -->
          <div class="card ai-block span-6" :class="{ expanded: isAiExpanded('risks') }">
            <button class="block-head" :aria-expanded="isAiExpanded('risks')" aria-label="展开或收起风险与数据缺口" @click="toggleAiCard('risks')">

              <span class="block-title">风险与数据缺口</span>
              <span class="block-toggle">{{ isAiExpanded('risks') ? '收起' : '展开' }}</span>
            </button>
            <div v-if="!isAiExpanded('risks')" class="block-preview" @click="toggleAiCard('risks')">
              <div v-if="aiReport.narrative?.risks?.length" class="preview-text">
                {{ aiReport.narrative.risks[0] }}
              </div>
              <div v-else-if="aiReport.narrative?.data_gaps?.length" class="preview-text">
                {{ aiReport.narrative.data_gaps[0] }}
              </div>
              <div v-else class="muted">暂无</div>
              <div class="muted preview-hint">点击展开查看全部风险与缺口</div>
            </div>
            <div v-else class="block-body">
              <div class="card-head"><h3>风险与数据缺口</h3></div>
              <ul v-if="aiReport.narrative?.risks?.length" class="list">
                <li v-for="(r, i) in aiReport.narrative.risks" :key="i">{{ r }}</li>
              </ul>
              <ul v-if="aiReport.narrative?.data_gaps?.length" class="list block-top">
                <li v-for="(d, i) in aiReport.narrative.data_gaps" :key="i">{{ d }}</li>
              </ul>
              <div v-if="!aiReport.narrative?.risks?.length && !aiReport.narrative?.data_gaps?.length" class="muted">暂无</div>
            </div>
          </div>
        </div>
      </template>
      <div v-else class="center-state"><p class="muted">该范围尚未生成过简报</p></div>
    </section>
  </main>
</template>

<style>
html { scroll-behavior: smooth; }
html, body { margin: 0; min-height: 100%; }
body {
  background: #f5f5f7;
  color: #1d1d1f;
  -webkit-font-smoothing: antialiased;
}
#app { width: 100%; max-width: none; margin: 0; padding: 0; text-align: left; }
</style>

<style scoped>
.app, .app * { box-sizing: border-box; }
.app {
  min-height: 100vh;
  background: #f5f5f7;
  color: #1d1d1f;
  font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "SF Pro Text",
    "PingFang SC", "Helvetica Neue", "Microsoft YaHei", sans-serif;
  font-size: 14px;
  line-height: 1.6;
  padding: 84px 24px 0;
}

/* 悬浮椭圆磨砂导航 */
.topbar {
  position: fixed;
  top: 18px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 100;
  padding: 6px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.58);
  backdrop-filter: saturate(180%) blur(22px);
  -webkit-backdrop-filter: saturate(180%) blur(22px);
  border: 1px solid rgba(0, 0, 0, 0.08);
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.06);
}
.nav { display: flex; align-items: center; justify-content: center; gap: 2px; }
.nav-btn {
  border: none;
  background: transparent;
  padding: 8px 16px;
  border-radius: 999px;
  font-size: 13px;
  font-weight: 500;
  color: #6e6e73;
  cursor: pointer;
  transition: all 0.2s ease;
  white-space: nowrap;
  font-family: inherit;
}
.nav-btn:hover { color: #1d1d1f; background: rgba(0, 0, 0, 0.04); }
.nav-btn.active { color: #1d1d1f; background: rgba(0, 0, 0, 0.08); font-weight: 600; }

/* Hero */
.hero {
  position: relative;
  min-height: calc(100vh - 84px);
  display: flex;
  align-items: center;
  justify-content: center;
  text-align: center;
  padding: 48px 24px 96px;
  overflow: visible;
}
.hero::after {
  content: "";
  position: absolute;
  left: 50%;
  bottom: -110px;
  transform: translateX(-50%);
  width: 160%;
  height: 220px;
  border-radius: 50% 50% 0 0 / 100% 100% 0 0;
  background: radial-gradient(ellipse at 50% 100%,
    rgba(0, 0, 0, 0.18) 0%,
    rgba(0, 0, 0, 0.07) 38%,
    rgba(0, 0, 0, 0) 72%);
  pointer-events: none;
  z-index: 0;
}
.hero-inner { position: relative; z-index: 1; max-width: 820px; }
@keyframes fadeUp {
  from { opacity: 0; transform: translateY(28px); }
  to { opacity: 1; transform: translateY(0); }
}
.hero-kicker {
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.14em;
  color: #6e6e73;
  margin-bottom: 18px;
  text-transform: uppercase;
  animation: fadeUp 1.2s cubic-bezier(0.22, 1, 0.36, 1) both;
}
.hero-title {
  margin: 0;
  font-size: clamp(42px, 6vw, 76px);
  font-weight: 700;
  letter-spacing: -0.03em;
  line-height: 1.08;
  color: #1d1d1f;
  animation: fadeUp 1.6s 0.1s cubic-bezier(0.22, 1, 0.36, 1) both;
}
.hero-desc {
  margin: 24px auto 36px;
  max-width: 600px;
  font-size: 15px;
  line-height: 1.65;
  color: #6e6e73;
  animation: fadeUp 1.6s 0.2s cubic-bezier(0.22, 1, 0.36, 1) both;
}
.hero-actions {
  display: flex;
  justify-content: center;
  gap: 14px;
  flex-wrap: wrap;
  animation: fadeUp 1.6s 0.3s cubic-bezier(0.22, 1, 0.36, 1) both;
}
.scroll-hint {
  margin-top: 64px;
  display: inline-flex;
  color: #6e6e73;
  font-size: 12px;
  cursor: pointer;
  animation: fadeUp 1.6s 0.4s cubic-bezier(0.22, 1, 0.36, 1) both;
  user-select: none;
}

.content { max-width: 1180px; margin: 0 auto; padding: 40px 24px 80px; }

.overview-content {
  position: relative;
  z-index: 1;
  padding-top: 24px;
  scroll-margin-top: 84px;
}

.stack { display: flex; flex-direction: column; gap: 24px; }
.page-head { display: flex; align-items: flex-start; justify-content: space-between; margin-bottom: 24px; gap: 16px; }
.page-desc { margin: 6px 0 0; color: #6e6e73; font-size: 13px; }
h1 { margin: 0; font-size: 28px; font-weight: 700; letter-spacing: -0.02em; color: #1d1d1f; }
h2 { margin: 0; font-size: 19px; font-weight: 600; letter-spacing: -0.01em; color: #1d1d1f; }
h3 { margin: 0; font-size: 15px; font-weight: 600; color: #1d1d1f; }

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
.toolbar-card { padding: 18px 24px; }

/* 上方大框：左标题、中饼图、右 KPI */
.overview-hero {
  display: grid;
  grid-template-columns: 200px 1fr 220px;
  gap: 24px;
  align-items: center;
  padding: 24px 28px;
}

.overview-title {
  display: flex;
  flex-direction: column;
  justify-content: center;
}

.overview-brand {
  margin: 0;
  font-size: 22px;
  font-weight: 700;
  letter-spacing: -0.01em;
  color: #1d1d1f;
}

.overview-desc {
  margin: 10px 0 0;
  font-size: 12px;
  line-height: 1.55;
  color: #6e6e73;
  max-width: 260px;
}

.overview-sub {
  margin: 4px 0 0;
  font-size: 13px;
  color: #6e6e73;
}

.overview-chart {
  min-width: 0;
  border-left: 1px solid #e5e5ea;
  padding-left: 24px;
}

.overview-chart .chart { height: 300px; }
.overview-kpis {
  display: flex;
  flex-direction: column;
  gap: 16px;
  border-left: 1px solid #e5e5ea;
  padding-left: 28px;
}
.overview-kpis .kpi-item { padding: 0; border: none; }
.overview-kpis .kpi-item .label { color: #6e6e73; font-size: 13px; margin-bottom: 6px; }
.overview-kpis .kpi-item .value {
  font-size: 30px;
  font-weight: 600;
  letter-spacing: -0.02em;
  font-variant-numeric: tabular-nums;
  color: #1d1d1f;
}

/* 下方错落缩略卡片 */
.overview-blocks {
  display: grid;
  grid-template-columns: repeat(12, minmax(0, 1fr));
  gap: 24px;
}
.block-card {
  padding: 0;
  overflow: hidden;
  grid-column: span 6;
}
.span-7 { grid-column: span 7; }
.span-5 { grid-column: span 5; }
.span-6 { grid-column: span 6; }
.block-card.expanded { grid-column: 1 / -1; }
.block-head {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 20px 24px;
  background: transparent;
  border: none;
  cursor: pointer;
  font-family: inherit;
  text-align: left;
}
.block-title { font-size: 16px; font-weight: 600; color: #1d1d1f; }
.block-toggle { font-size: 12px; color: #6e6e73; }
.block-preview { padding: 0 24px 24px; cursor: pointer; }
.block-body { padding: 0 24px 24px; }
.preview-row {
  display: flex;
  justify-content: space-between;
  padding: 8px 0;
  border-bottom: 1px solid #f0f0f2;
  font-size: 13px;
}
.preview-row strong { font-variant-numeric: tabular-nums; }
.preview-list {
  list-style: none;
  padding: 0;
  margin: 10px 0 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
  font-size: 13px;
}
.preview-list li { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.preview-metrics {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
}
.preview-metrics strong { font-size: 28px; font-variant-numeric: tabular-nums; }
.preview-hint { margin-top: 12px; font-size: 12px; }
.preview-kpis { display: flex; gap: 24px; flex-wrap: wrap; }
.preview-kpi span { display: block; font-size: 12px; color: #6e6e73; margin-bottom: 4px; }
.preview-kpi strong { font-size: 22px; font-variant-numeric: tabular-nums; }
.preview-text { font-size: 13px; color: #1d1d1f; line-height: 1.6; }

.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 16px;
}
.chart-wrap { position: relative; }
.chart { width: 100%; height: 320px; }
.chart-error { padding: 40px 0; text-align: center; }
.empty { position: absolute; inset: 0; display: grid; place-items: center; color: #6e6e73; }
.trend-chart-wrap { position: relative; }
.trend-chart { width: 100%; height: 340px; }

.inline { display: flex; align-items: center; gap: 10px; }
.inline.wrap { flex-wrap: wrap; }
.right { text-align: right; }
.muted { color: #6e6e73; font-size: 13px; }
.mono { font-family: Consolas, monospace; font-size: 13px; color: #1d1d1f; }

.select, .input {
  height: 36px;
  padding: 0 12px;
  border: 1px solid #d2d2d7;
  border-radius: 10px;
  background: #ffffff;
  color: #1d1d1f;
  font-size: 13px;
  outline: none;
  transition: border-color 0.2s ease, box-shadow 0.2s ease;
}
.select:focus, .input:focus {
  border-color: #1d1d1f;
  box-shadow: 0 0 0 3px rgba(29, 29, 31, 0.12);
}
.btn {
  height: 36px;
  padding: 0 18px;
  border: 1px solid #d2d2d7;
  border-radius: 999px;
  background: #ffffff;
  color: #1d1d1f;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.2s ease;
  white-space: nowrap;
}
.btn:hover:not(:disabled) { background: #f5f5f7; }
.btn:disabled { opacity: 0.45; cursor: not-allowed; }
.btn.primary { background: #1d1d1f; border-color: #1d1d1f; color: #ffffff; font-weight: 600; }
.btn.primary:hover:not(:disabled) { background: #333336; }
.btn.small { height: 30px; padding: 0 12px; font-size: 12px; }

.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 13.5px; }
th, td {
  padding: 14px 16px;
  border-bottom: 1px solid #e5e5ea;
  text-align: left;
  white-space: nowrap;
}
th { color: #6e6e73; font-weight: 500; font-size: 12px; background: #f9f9fb; }
tr:hover td { background: #fbfbfd; }
.empty-cell { text-align: center; color: #6e6e73; padding: 40px; }

.tag {
  display: inline-block;
  padding: 2px 10px;
  border: 1px solid #d2d2d7;
  border-radius: 999px;
  color: #1d1d1f;
  font-size: 12px;
  line-height: 1.5;
  white-space: nowrap;
  background: #ffffff;
}
.grade { font-weight: 600; }

.pager { display: flex; align-items: center; justify-content: space-between; padding-top: 20px; }
.table-loading, .center-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 14px;
  min-height: 240px;
  color: #6e6e73;
}
.center-state.small { min-height: 160px; }
.spinner {
  width: 24px; height: 24px;
  border: 2px solid #e5e5ea;
  border-top-color: #1d1d1f;
  border-radius: 50%;
  animation: spin 0.8s linear infinite;
}
.spinner.small { width: 16px; height: 16px; }
@keyframes spin { to { transform: rotate(360deg); } }
.error-text { color: #dc2626; margin: 0; }
.success-text { color: #10b981; margin: 0 0 8px; }

.form-card { margin-bottom: 20px; }
.form-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)) auto; gap: 16px; align-items: end; }
.field { display: flex; flex-direction: column; gap: 6px; }
.field label, .field-label { font-size: 12px; color: #6e6e73; }
.field-action { justify-content: flex-end; }

.order-card { padding: 8px 0; }
.order-list { display: flex; flex-direction: column; }
.order-header, .order-row {
  display: grid;
  grid-template-columns: 2.1fr 1.1fr 0.8fr 1.7fr 1.4fr;
  gap: 16px;
  align-items: center;
  padding: 0 24px;
}
.order-header { height: 44px; color: #6e6e73; font-size: 12px; border-bottom: 1px solid #e5e5ea; }
.order-row { padding-top: 18px; padding-bottom: 18px; border-bottom: 1px solid #f0f0f2; }
.order-row:last-child { border-bottom: none; }
.order-no { font-weight: 600; margin-bottom: 4px; }
.order-numbers { display: flex; align-items: center; gap: 6px; font-variant-numeric: tabular-nums; }
.slash { color: #d2d2d7; }
.order-times { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: #6e6e73; line-height: 1.5; }
.order-actions { display: flex; gap: 6px; flex-wrap: wrap; }

/* AI 缩略卡片与弹出动画 */
@keyframes cardPop {
  from { opacity: 0; transform: translateY(22px); }
  to { opacity: 1; transform: translateY(0); }
}
.ai-grid {
  display: grid;
  grid-template-columns: repeat(12, minmax(0, 1fr));
  gap: 24px;
}

.ai-grid { position: relative; }
.ai-grid.is-loading .ai-block { opacity: 0.55; pointer-events: none; }
.ai-overlay {
  position: absolute;
  inset: 0;
  z-index: 5;
  display: grid;
  place-items: center;
  border-radius: 18px;
  background: rgba(245, 245, 247, 0.72);
  color: #1d1d1f;
  font-size: 14px;
  font-weight: 500;
}

.ai-block {
  padding: 0;
  overflow: hidden;
  grid-column: span 6;
  animation: cardPop 0.95s cubic-bezier(0.22, 1, 0.36, 1) backwards;
}
.ai-block:nth-child(1) { animation-delay: 0.05s; }
.ai-block:nth-child(2) { animation-delay: 0.10s; }
.ai-block:nth-child(3) { animation-delay: 0.15s; }
.ai-block:nth-child(4) { animation-delay: 0.20s; }
.ai-block:nth-child(5) { animation-delay: 0.25s; }
.ai-block:nth-child(6) { animation-delay: 0.30s; }
.ai-block.expanded { grid-column: 1 / -1; }
.ai-preview-summary {
  margin: 0;
  font-size: 14px;
  line-height: 1.6;
  color: #1d1d1f;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.summary {
  margin: 0 0 16px;
  padding: 16px;
  background: #f5f5f7;
  border-left: 3px solid #1d1d1f;
  border-radius: 8px;
  font-size: 15px;
  line-height: 1.7;
}
.block { margin-top: 16px; }
.block-top { margin-top: 10px; }
.block h3 { margin-bottom: 12px; }
.list { list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: 10px; }
.list li { display: flex; flex-direction: column; gap: 6px; color: #1d1d1f; line-height: 1.6; }
.kv {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 0;
  border-bottom: 1px solid #f0f0f2;
  font-size: 13px;
  color: #6e6e73;
}
.kv strong { color: #1d1d1f; font-weight: 600; }
.kv:last-of-type { border-bottom: none; }
.ai-footer { color: #6e6e73; font-size: 12px; text-align: right; padding: 0 4px; }
.empty-panel { text-align: center; padding: 56px 24px; }
.empty-panel h2 { margin-bottom: 12px; }
.toolbar-card { margin-bottom: 24px; }
.toolbar { display: flex; justify-content: space-between; align-items: center; gap: 16px; flex-wrap: wrap; }

.ai-history { margin-top: 16px; padding-top: 16px; border-top: 1px solid #e5e5ea; }
.history-list { display: flex; flex-direction: column; gap: 10px; }
.history-item {
  display: grid;
  grid-template-columns: auto auto auto 1fr;
  gap: 14px;
  align-items: center;
  padding: 12px 14px;
  border: 1px solid #e5e5ea;
  border-radius: 12px;
  background: #fbfbfd;
  color: #1d1d1f;
  font-size: 12px;
  cursor: pointer;
  text-align: left;
  transition: border-color 0.2s ease, background 0.2s ease;
}
.history-item:hover { border-color: #1d1d1f; background: #f5f5f7; }
.history-summary { color: #6e6e73; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

.ai-history-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}

.finding-toggle {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  background: transparent;
  border: none;
  color: #1d1d1f;
  font-size: 13px;
  line-height: 1.6;
  text-align: left;
  cursor: pointer;
  padding: 0;
  font-family: inherit;
}
.finding-toggle:hover { color: #3a3a3c; }
.finding-evidence {
  margin-top: 8px;
  padding: 12px 14px;
  background: #f5f5f7;
  border: 1px solid #e5e5ea;
  border-radius: 8px;
}
.finding-evidence pre {
  margin: 0;
  color: #6e6e73;
  font-size: 12px;
  white-space: pre-wrap;
  word-break: break-word;
}

@media (max-width: 960px) {
  .app { padding: 78px 16px 0; }
  .topbar { top: 12px; max-width: calc(100vw - 24px); overflow-x: auto; }
  .nav { gap: 0; }
  .nav-btn { padding: 8px 12px; font-size: 12px; }
  .overview-hero { grid-template-columns: 1fr; gap: 20px; }
  .overview-kpis { border-left: none; border-top: 1px solid #e5e5ea; padding-left: 0; padding-top: 20px; }
  .overview-blocks { grid-template-columns: 1fr; }
  .block-card, .span-7, .span-5, .span-6 { grid-column: 1 / -1; }
  .form-grid { grid-template-columns: 1fr 1fr; }
  .order-header { display: none; }
  .order-row { grid-template-columns: 1fr; gap: 12px; padding: 20px 24px; }
  .ai-grid { grid-template-columns: 1fr; }
  .ai-block { grid-column: 1 / -1; }
  .content { padding: 28px 16px 64px; }
}
</style>