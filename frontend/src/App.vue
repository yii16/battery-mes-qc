<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { http } from './api/http'

const activeTab = ref('dashboard')
const loading = ref(true)
const tableLoading = ref(false)
const errorMsg = ref('')
const tableError = ref('')
const chartError = ref('')

const dashboardData = ref({
  totalOutput: 0,
  passRate: null,
  defectRate: null,
  grades: [],
  results: []
})

const currentPage = ref(1)
const pageSize = 5
const totalItems = ref(0)
const totalPages = ref(0)
const selectedGrade = ref('')
const appliedGrade = ref('')

const ordersData = ref([])
const ordersLoading = ref(false)
const ordersLoaded = ref(false)
const ordersError = ref('')

const chartRef = ref(null)
let chart = null
let chartElement = null
let resizeObserver = null
let echartsPromise = null
let chartRenderVersion = 0
let disposed = false

const gradeLabels = {
  A: 'A级',
  B: 'B级',
  C: 'C级',
  REJECT: '废品'
}

const gradeColors = {
  'A级': '#10b981',
  'B级': '#3b82f6',
  'C级': '#f59e0b',
  '废品': '#ef4444'
}

const orderStatuses = {
  CREATED: { text: '已创建', color: '#6b7280' },
  RELEASED: { text: '已下达', color: '#3b82f6' },
  PROD: { text: '生产中', color: '#d97706' },
  DONE: { text: '已完成', color: '#059669' }
}

const integerFormatter = new Intl.NumberFormat('zh-CN')

const hasChartData = computed(() =>
  dashboardData.value.grades.some((item) => item.value > 0)
)

const isDashboardBusy = computed(
  () => loading.value || tableLoading.value
)

function toNumber(value) {
  if (value === null || value === undefined || value === '') return null
  const number = Number(value)
  return Number.isFinite(number) ? number : null
}

function formatNumber(value, digits = 1) {
  const number = toNumber(value)
  return number === null ? '—' : number.toFixed(digits)
}

function formatInteger(value) {
  const number = toNumber(value)
  return number === null ? '—' : integerFormatter.format(number)
}

function formatPercent(value) {
  const number = toNumber(value)
  return number === null ? '—' : `${number.toFixed(1)}%`
}

function formatCapacity(value) {
  const number = toNumber(value)
  return number === null ? '—' : (number * 1000).toFixed(1)
}

function getGradeLabel(grade) {
  return gradeLabels[grade] ?? grade ?? '未分选'
}

function getGradeColor(grade) {
  return gradeColors[getGradeLabel(grade)] ?? '#6b7280'
}

function getOrderStatus(status) {
  return orderStatuses[status] ?? {
    text: status || '未知状态',
    color: '#6b7280'
  }
}

function getErrorMessage(error) {
  const message = String(error?.message ?? '')
  const status = error?.response?.status

  if (/Network Error|Failed to fetch/i.test(message)) {
    return '无法连接后端，请检查后端服务和网络连接。'
  }

  if (status === 503 || message.includes('503')) {
    return '服务器暂时不可用，请稍后重试或检查数据库连接。'
  }

  if (/timeout/i.test(message) || error?.code === 'ECONNABORTED') {
    return '请求超时，请稍后重试。'
  }

  return message || '获取数据失败，请稍后重试。'
}

// 兼容 http 已解包、业务响应包装、原始 Axios 响应三种情况。
function unwrapResponse(response) {
  let body = response

  if (
    body &&
    typeof body === 'object' &&
    'status' in body &&
    'headers' in body &&
    'data' in body
  ) {
    body = body.data
  }

  if (
    body &&
    typeof body === 'object' &&
    'code' in body &&
    'data' in body
  ) {
    if (Number(body.code) !== 200) {
      throw new Error(body.msg || '接口返回异常')
    }
    body = body.data
  }

  if (!body || typeof body !== 'object') {
    throw new Error('接口返回的数据格式不正确')
  }

  return body
}

async function requestInspections(page, grade) {
  const params = {
    page,
    page_size: pageSize,
    is_final: true
  }

  if (grade) params.allocated_grade = grade

  const result = unwrapResponse(
    await http.get('/inspections', { params })
  )

  if (!Array.isArray(result.items)) {
    throw new Error('明细接口缺少 items 数组')
  }

  return result
}

function applyInspections(result, requestedPage, grade) {
  totalItems.value = toNumber(result.total) ?? 0
  totalPages.value =
    toNumber(result.pages) ?? Math.ceil(totalItems.value / pageSize)

  currentPage.value = toNumber(result.page) ?? requestedPage
  dashboardData.value.results = result.items
  appliedGrade.value = grade
  selectedGrade.value = grade
}

// 首屏、手动刷新：同时请求统计汇总和第一页明细。
async function fetchDashboardData() {
  if (tableLoading.value) return

  loading.value = true
  errorMsg.value = ''
  tableError.value = ''
  destroyChart()

  const grade = selectedGrade.value

  try {
    const [summaryResponse, inspections] = await Promise.all([
      http.get('/dashboard/summary'),
      requestInspections(1, grade)
    ])

    if (disposed) return

    const summary = unwrapResponse(summaryResponse)
    const distribution = summary.grade_distribution ?? {}

    dashboardData.value.totalOutput =
      toNumber(summary.inspected_count) ?? 0
    dashboardData.value.passRate =
      toNumber(summary.qualified_rate_pct)
    dashboardData.value.defectRate =
      toNumber(summary.defect_rate_pct)

    dashboardData.value.grades = Object.entries(distribution).map(
      ([gradeCode, count]) => ({
        name: getGradeLabel(gradeCode),
        value: toNumber(count) ?? 0
      })
    )

    applyInspections(inspections, 1, grade)
  } catch (error) {
    if (!disposed) errorMsg.value = getErrorMessage(error)
  } finally {
    if (!disposed) {
      loading.value = false
      await nextTick()
      if (!errorMsg.value) void renderChart()
    }
  }
}

// 翻页与筛选：只更新明细，请求成功后才切换页码。
async function fetchTablePage(page, grade = appliedGrade.value) {
  if (isDashboardBusy.value) return

  tableLoading.value = true
  tableError.value = ''

  try {
    const result = await requestInspections(page, grade)

    if (disposed) return

    applyInspections(result, page, grade)
  } catch (error) {
    if (!disposed) {
      selectedGrade.value = appliedGrade.value
      tableError.value =
        `${getErrorMessage(error)} 当前仍显示上次成功加载的数据。`
    }
  } finally {
    if (!disposed) tableLoading.value = false
  }
}

function changePage(delta) {
  if (isDashboardBusy.value) return

  const targetPage = currentPage.value + delta

  if (targetPage < 1 || targetPage > totalPages.value) return

  void fetchTablePage(targetPage)
}

function handleGradeChange() {
  void fetchTablePage(1, selectedGrade.value)
}

async function fetchOrdersData() {
  if (ordersLoading.value) return

  ordersLoading.value = true
  ordersError.value = ''

  try {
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
  } catch (error) {
    if (!disposed) ordersError.value = getErrorMessage(error)
  } finally {
    if (!disposed) ordersLoading.value = false
  }
}

function resizeChart() {
  chart?.resize()
}

function destroyChart() {
  chartRenderVersion += 1
  resizeObserver?.disconnect()
  resizeObserver = null
  chart?.dispose()
  chart = null
  chartElement = null
}

async function renderChart() {
  const element = chartRef.value

  if (
    disposed ||
    !element ||
    activeTab.value !== 'dashboard' ||
    loading.value ||
    errorMsg.value
  ) {
    return
  }

  const version = ++chartRenderVersion
  chartError.value = ''

  try {
    if (!echartsPromise) {
      echartsPromise = import('./charts/pieChart.js').catch((error) => {
        echartsPromise = null
        throw error
      })
    }

    const echarts = await echartsPromise

    // 动态加载期间可能切换页面或卸载组件。
    if (
      disposed ||
      version !== chartRenderVersion ||
      chartRef.value !== element ||
      activeTab.value !== 'dashboard'
    ) {
      return
    }

    if (!chart || chartElement !== element) {
      resizeObserver?.disconnect()
      chart?.dispose()

      chart = echarts.init(element)
      chartElement = element

      if (typeof ResizeObserver !== 'undefined') {
        resizeObserver = new ResizeObserver(resizeChart)
        resizeObserver.observe(element)
      }
    }

    chart.setOption({
      tooltip: {
        trigger: 'item',
        formatter: '{b}<br/>{c} 个（{d}%）',
        confine: true
      },
      legend: {
        type: 'scroll',
        bottom: 0,
        left: 'center'
      },
      series: [
        {
          id: 'grade-distribution',
          name: '档位分布',
          type: 'pie',
          radius: ['38%', '65%'],
          center: ['50%', '44%'],
          avoidLabelOverlap: true,
          stillShowZeroSum: false,
          label: { show: false },
          emphasis: {
            label: {
              show: true,
              formatter: '{b}\n{d}%',
              fontSize: 16,
              fontWeight: 'bold'
            }
          },
          itemStyle: {
            borderRadius: 5,
            borderColor: '#fff',
            borderWidth: 2
          },
          data: dashboardData.value.grades.map((item) => ({
            ...item,
            itemStyle: {
              color: gradeColors[item.name] ?? '#6b7280'
            }
          }))
        }
      ]
    })

    chart.resize()
  } catch (error) {
  if (disposed || version !== chartRenderVersion) return

  chartError.value = '图表加载失败，请检查网络后点击重试。'
  console.error('图表加载失败：', error)

  destroyChart()
}
}

watch(activeTab, async (tab) => {
  if (tab === 'orders') {
    if (!ordersLoaded.value) void fetchOrdersData()
    return
  }

  await nextTick()
  void renderChart()
})

onMounted(() => {
  window.addEventListener('resize', resizeChart)
  void fetchDashboardData()
})

onBeforeUnmount(() => {
  disposed = true
  window.removeEventListener('resize', resizeChart)
  destroyChart()
})
</script>

<template>
  <main class="dashboard-page">
    <header class="top-nav">
      <div class="logo">⚡ 电池 MES 质检系统</div>

      <nav class="tabs" aria-label="页面导航">
        <button
          type="button"
          :class="['tab-btn', { active: activeTab === 'dashboard' }]"
          @click="activeTab = 'dashboard'"
        >
          生产总览
        </button>
        <button
          type="button"
          :class="['tab-btn', { active: activeTab === 'orders' }]"
          @click="activeTab = 'orders'"
        >
          工单管理
        </button>
      </nav>
    </header>

    <div v-show="activeTab === 'dashboard'" class="dashboard-content">
      <div v-if="loading" class="loading-container" role="status">
        <div class="spinner"></div>
        <p>正在加载看板数据...</p>
      </div>

      <div v-else-if="errorMsg" class="error-container" role="alert">
        <p class="error-text">{{ errorMsg }}</p>
        <button class="primary-btn" @click="fetchDashboardData">
          重新加载
        </button>
      </div>

      <template v-else>
        <div class="page-header">
          <div>
            <h1>生产质检总览</h1>
            <p class="page-description">
              汇总指标展示接口统计范围内的数据，档位筛选仅作用于明细。
            </p>
          </div>
          <button
            class="secondary-btn"
            :disabled="isDashboardBusy"
            @click="fetchDashboardData"
          >
            刷新看板
          </button>
        </div>

        <section class="cards" aria-label="质检统计">
          <article class="card">
            <h2 class="card-label">已检测电芯数</h2>
            <div class="card-value text-blue">
              {{ formatInteger(dashboardData.totalOutput) }}
              <span class="card-unit">个</span>
            </div>
          </article>

          <article class="card">
            <h2 class="card-label">合格率</h2>
            <div class="card-value text-green">
              {{ formatPercent(dashboardData.passRate) }}
            </div>
          </article>

          <article class="card">
            <h2 class="card-label">不良率</h2>
            <div class="card-value text-red">
              {{ formatPercent(dashboardData.defectRate) }}
            </div>
          </article>
        </section>

        <section class="panel">
          <div class="panel-header">
            <h2>档位分布</h2>
          </div>

          <div class="chart-wrapper">
  <div
    ref="chartRef"
    class="chart"
    role="img"
    aria-label="电芯分选档位分布"
  ></div>

  <div v-if="chartError" class="chart-feedback" role="alert">
    <p class="error-text">{{ chartError }}</p>
    <button
      type="button"
      class="primary-btn"
      @click="renderChart"
    >
      重试加载图表
    </button>
  </div>

  <div v-else-if="!hasChartData" class="chart-empty">
    暂无统计数据
  </div>
</div>
        </section>

        <section class="panel">
          <div class="panel-header">
            <h2>电芯分选结果明细（最终定档）</h2>

            <div class="table-toolbar">
              <select
                v-model="selectedGrade"
                class="grade-select"
                aria-label="按档位筛选"
                :disabled="isDashboardBusy"
                @change="handleGradeChange"
              >
                <option value="">全部档位</option>
                <option value="A">仅看 A级</option>
                <option value="B">仅看 B级</option>
                <option value="C">仅看 C级</option>
                <option value="REJECT">仅看 废品</option>
              </select>

              <span class="panel-description">
                共 {{ formatInteger(totalItems) }} 条记录
              </span>
            </div>
          </div>

          <!-- 固定占位，加载提示出现时不会推动表格跳动。 -->
          <div class="table-status" role="status" aria-live="polite">
            <template v-if="tableLoading">
              <span class="spinner spinner-small"></span>
              <span>正在加载，请稍候...</span>
            </template>
            <span v-else-if="tableError" class="error-text">
              {{ tableError }}
            </span>
          </div>

          <!-- 请求期间保留当前表格，成功后再更新内容和页码。 -->
          <div class="table-wrapper" :aria-busy="tableLoading">
            <table>
              <thead>
                <tr>
                  <th scope="col">电芯条码</th>
                  <th scope="col" class="numeric">放电容量（mAh）</th>
                  <th scope="col" class="numeric">内阻（mΩ）</th>
                  <th scope="col">分选结果</th>
                </tr>
              </thead>

              <tbody>
                <tr
                  v-for="row in dashboardData.results"
                  :key="row.result_id ?? row.cell_code"
                >
                  <td class="cell-code">{{ row.cell_code }}</td>
                  <td class="numeric">
                    {{ formatCapacity(row.actual_capacity) }}
                  </td>
                  <td class="numeric">
                    {{ formatNumber(row.acir_value, 4) }}
                  </td>
                  <td>
                    <span
                      class="grade-text"
                      :style="{ color: getGradeColor(row.allocated_grade) }"
                    >
                      {{ getGradeLabel(row.allocated_grade) }}
                    </span>
                  </td>
                </tr>

                <tr v-if="dashboardData.results.length === 0">
                  <td colspan="4" class="table-empty">
                    暂无符合条件的分选记录
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <div class="pagination">
            <span class="page-info">
              <template v-if="totalPages > 0">
                第 {{ currentPage }} 页 / 共 {{ totalPages }} 页
              </template>
              <template v-else>暂无分页数据</template>
            </span>

            <div class="page-buttons">
              <button
                class="secondary-btn"
                :disabled="isDashboardBusy || currentPage <= 1"
                @click="changePage(-1)"
              >
                上一页
              </button>
              <button
                class="secondary-btn"
                :disabled="
                  isDashboardBusy ||
                  totalPages === 0 ||
                  currentPage >= totalPages
                "
                @click="changePage(1)"
              >
                下一页
              </button>
            </div>
          </div>
        </section>
      </template>
    </div>

    <div v-show="activeTab === 'orders'" class="dashboard-content">
      <div class="page-header">
        <div>
          <h1>生产工单状态看板</h1>
          <p class="page-description">
            监控工单执行状态，当前展示接口第一页，最多 20 条。
          </p>
        </div>
        <button
          class="secondary-btn"
          :disabled="ordersLoading"
          @click="fetchOrdersData"
        >
          {{ ordersLoading ? '加载中...' : '刷新工单' }}
        </button>
      </div>

      <section class="panel">
        <p v-if="ordersError" class="error-text" role="alert">
          {{ ordersError }}
        </p>

        <div
          v-if="ordersLoading && !ordersLoaded"
          class="orders-loading"
          role="status"
        >
          <div class="spinner"></div>
          <span>正在加载工单...</span>
        </div>

        <div v-else class="table-wrapper" :aria-busy="ordersLoading">
          <table>
            <thead>
              <tr>
                <th scope="col">工单编号</th>
                <th scope="col">批次号</th>
                <th scope="col">型号</th>
                <th scope="col" class="numeric">计划数量</th>
                <th scope="col" class="numeric">已完成</th>
                <th scope="col">工单状态</th>
              </tr>
            </thead>

            <tbody>
              <tr
                v-for="order in ordersData"
                :key="order.order_id ?? order.order_no"
              >
                <td class="cell-code">{{ order.order_no }}</td>
                <td>{{ order.batch_no }}</td>
                <td>{{ order.model_id }}</td>
                <td class="numeric">
                  {{ formatInteger(order.target_quantity) }}
                </td>
                <td class="numeric">
                  {{ formatInteger(order.completed_quantity) }}
                </td>
                <td>
                  <span
                    class="status-badge"
                    :style="{
                      color: getOrderStatus(order.order_status).color,
                      borderColor: getOrderStatus(order.order_status).color,
                      backgroundColor:
                        getOrderStatus(order.order_status).color + '15'
                    }"
                  >
                    {{ getOrderStatus(order.order_status).text }}
                  </span>
                </td>
              </tr>

              <tr v-if="ordersData.length === 0">
                <td colspan="6" class="table-empty">
                  {{ ordersError ? '工单加载失败，请点击刷新重试' : '暂无工单数据' }}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </div>
  </main>
</template>

<style>
html,
body {
  margin: 0;
  min-width: 320px;
  min-height: 100%;
}

body {
  display: block;
  background: #f3f6fb;
}

#app {
  width: 100%;
  max-width: none;
  margin: 0;
  padding: 0;
  text-align: left;
}
</style>

<style scoped>
.dashboard-page,
.dashboard-page * {
  box-sizing: border-box;
}

.dashboard-page {
  min-height: 100vh;
  padding: 24px;
  background: #f3f6fb;
  color: #1f2937;
  font-family:
    -apple-system, BlinkMacSystemFont, 'Segoe UI',
    'Microsoft YaHei', sans-serif;
  line-height: 1.5;
}

button,
select {
  font: inherit;
}

.dashboard-content,
.top-nav {
  max-width: 1440px;
  margin: 0 auto;
}

.top-nav {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 24px;
  padding: 14px 24px;
  border-radius: 12px;
  background: #fff;
  box-shadow: 0 2px 8px rgb(0 0 0 / 4%);
}

.logo {
  font-size: 20px;
  font-weight: 700;
}

.tabs,
.page-buttons,
.table-toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.tab-btn {
  padding: 8px 20px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: #6b7280;
  cursor: pointer;
}

.tab-btn:hover {
  background: #f3f4f6;
}

.tab-btn.active {
  background: #2563eb;
  color: #fff;
}

.page-header,
.panel-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 20px;
}

.page-header h1 {
  margin: 0;
  font-size: 24px;
}

.page-description {
  margin: 8px 0 0;
  color: #6b7280;
  font-size: 13px;
}

.cards {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 16px;
  margin-bottom: 24px;
}

.card,
.panel {
  min-width: 0;
  padding: 20px;
  border: 1px solid #e5e7eb;
  border-radius: 12px;
  background: #fff;
  box-shadow: 0 2px 8px rgb(0 0 0 / 4%);
}

.card-label {
  margin: 0 0 8px;
  color: #6b7280;
  font-size: 14px;
  font-weight: 500;
}

.card-value {
  font-size: 34px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}

.card-unit {
  color: #6b7280;
  font-size: 14px;
  font-weight: 400;
}

.text-blue {
  color: #2563eb;
}

.text-green {
  color: #047857;
}

.text-red,
.error-text {
  color: #dc2626;
}

.panel {
  margin-bottom: 24px;
}

.panel-header {
  margin-bottom: 12px;
}

.panel-header h2 {
  margin: 0;
  font-size: 18px;
}

.panel-description,
.page-info {
  color: #6b7280;
  font-size: 14px;
}

.chart-wrapper {
  position: relative;
}

.chart {
  width: 100%;
  height: 360px;
}

.chart-empty {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  background: #fff;
  color: #6b7280;
}

.table-status {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 36px;
  padding: 6px 0;
  color: #2563eb;
  font-size: 13px;
}

.table-wrapper {
  overflow-x: auto;
}

table {
  width: 100%;
  min-width: 640px;
  border-collapse: collapse;
  font-size: 14px;
}

th,
td {
  padding: 14px 12px;
  border-bottom: 1px solid #e5e7eb;
  text-align: left;
  white-space: nowrap;
}

th {
  background: #f9fafb;
  color: #4b5563;
  font-weight: 600;
}

tbody tr:hover {
  background: #f8fafc;
}

.numeric {
  text-align: right;
  font-variant-numeric: tabular-nums;
}

.cell-code {
  font-family: Consolas, 'Courier New', monospace;
}

.grade-text {
  font-weight: 700;
}

.table-empty {
  padding: 40px 12px;
  color: #6b7280;
  text-align: center;
}

.status-badge {
  display: inline-block;
  padding: 4px 10px;
  border: 1px solid;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
}

.grade-select,
.secondary-btn,
.primary-btn {
  padding: 7px 14px;
  border: 1px solid #d1d5db;
  border-radius: 6px;
  background: #fff;
  color: #374151;
  font-size: 14px;
  cursor: pointer;
}

.primary-btn {
  border-color: #2563eb;
  background: #2563eb;
  color: #fff;
}

.secondary-btn:hover:not(:disabled) {
  border-color: #93c5fd;
  background: #eff6ff;
}

button:disabled,
select:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

button:focus-visible,
select:focus-visible {
  outline: 2px solid #2563eb;
  outline-offset: 3px;
}

.pagination {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  margin-top: 20px;
  padding-top: 16px;
  border-top: 1px solid #f3f4f6;
}

.loading-container,
.error-container,
.orders-loading {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 16px;
  min-height: 50vh;
  color: #6b7280;
}

.orders-loading {
  min-height: 200px;
}

.error-container {
  text-align: center;
}

.spinner {
  width: 36px;
  height: 36px;
  flex-shrink: 0;
  border: 3px solid #e5e7eb;
  border-top-color: #2563eb;
  border-radius: 50%;
  animation: spin 0.8s linear infinite;
}

.spinner-small {
  width: 16px;
  height: 16px;
  border-width: 2px;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

@media (max-width: 768px) {
  .dashboard-page {
    padding: 16px;
  }

  .top-nav {
    flex-direction: column;
    padding: 16px;
  }

  .cards {
    grid-template-columns: 1fr;
  }

  .card,
  .panel {
    padding: 16px;
  }

  .page-header h1 {
    font-size: 21px;
  }

  .chart {
    height: 300px;
  }
}

.chart-feedback {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  padding: 24px;
  background: #fff;
  text-align: center;
}

.chart-feedback p {
  margin: 0;
}
</style>