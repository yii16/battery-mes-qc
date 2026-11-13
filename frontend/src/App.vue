<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch, nextTick } from 'vue'
import * as echarts from 'echarts'
import { http } from './api/http'

// 初始数据全空
const dashboardData = ref({
  totalOutput: 0,
  passRate: 0,
  defectRate: 0,
  grades: [],
  results: []
})

const loading = ref(true)
const errorMsg = ref('')

// ================= 新增：分页状态 =================
const currentPage = ref(1)
const pageSize = ref(5)
const totalItems = ref(0)
const totalPages = ref(0)
const selectedGrade = ref('')

// ================= 核心数据请求 =================
async function fetchData() {
  loading.value = true
  errorMsg.value = ''
  try {
    // 1. 获取汇总数据（不分页）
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

    // 2. 获取明细数据（带分页参数）
    
    const params = { 
      page: currentPage.value, 
      page_size: pageSize.value 
    }
    if (selectedGrade.value) {
      params.allocated_grade = selectedGrade.value
    }
    const inspections = await http.get('/inspections', { params })
    
    // 更新分页信息
    totalItems.value = inspections.total || 0
    totalPages.value = inspections.pages || 0
    
    // 更新表格数据
    dashboardData.value.results = (inspections.items || []).map(item => ({
      cellCode: item.cell_code,
      capacity: (item.actual_capacity * 1000).toFixed(1),
      resistance: item.acir_value,
      grade: item.allocated_grade === 'REJECT' ? '废品' : item.allocated_grade + '级'
    }))

  } catch (error) {
    console.error(error)
    errorMsg.value = '获取数据失败：' + error.message
  } finally {
    loading.value = false
  }
}

// ================= 分页按钮点击事件 =================
function changePage(delta) {
  const newPage = currentPage.value + delta
  if (newPage >= 1 && newPage <= totalPages.value) {
    currentPage.value = newPage
    fetchData() // 重新请求数据
  }
}

// 新增：下拉框改变时触发
function handleGradeChange() {
  currentPage.value = 1 // 切换条件时，强制回到第一页
  fetchData()           // 重新拉取数据
}

// 后续 ECharts 逻辑不变
const gradeColors = {
  'A级': '#10b981', 'B级': '#3b82f6', 'C级': '#f59e0b', '废品': '#ef4444'
}
const chartRef = ref(null)
let chart = null
let resizeObserver = null

const hasChartData = computed(() => dashboardData.value.totalOutput > 0)
const integerFormatter = new Intl.NumberFormat('zh-CN')
function formatPercent(value) {
  if (value === null || typeof value !== 'number') return '—'
  return value.toFixed(1) + '%'
}
function getGradeColor(grade) {
  return gradeColors[grade] ?? '#6b7280'
}

function updateChart() {
  if (!chart) return
  chart.setOption({
    tooltip: { trigger: 'item', formatter: '{b}<br/>{c} 个（{d}%）', confine: true },
    legend: { type: 'scroll', bottom: 0, left: 'center' },
    series: [{
      id: 'grade-distribution',
      type: 'pie',
      radius: ['38%', '65%'],
      center: ['50%', '44%'],
      avoidLabelOverlap: true,
      stillShowZeroSum: false,
      label: { show: false },
      emphasis: { label: { show: true, formatter: '{b}\n{d}%', fontSize: 16, fontWeight: 'bold' } },
      itemStyle: { borderRadius: 5, borderColor: '#fff', borderWidth: 2 },
      data: dashboardData.value.grades.map((item) => ({
        name: item.name, value: item.value, itemStyle: { color: getGradeColor(item.name) }
      }))
    }]
  })
}

function resizeChart() { chart?.resize() }

onMounted(async () => {
  await fetchData()
  nextTick(() => {
    setTimeout(() => {
      if (chartRef.value) {
        chart = echarts.init(chartRef.value)
        if (typeof ResizeObserver !== 'undefined') {
          resizeObserver = new ResizeObserver(resizeChart)
          resizeObserver.observe(chartRef.value)
        }
        updateChart()
      }
    }, 100)
  })
})

watch(() => dashboardData.value.grades, updateChart, { deep: true })

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  chart?.dispose()
  chart = null
})
</script>

<template>
  <main class="dashboard-page">
    <div v-if="loading && currentPage === 1" style="text-align:center; padding: 100px; font-size: 20px; color: #666;">
      正在加载真实数据...
    </div>
    
    <div v-else-if="errorMsg" style="text-align:center; padding: 100px; font-size: 20px; color: red;">
      {{ errorMsg }}
      <br><br>
      <button @click="fetchData" style="padding: 8px 16px; cursor: pointer;">重试</button>
    </div>

    <div v-else class="dashboard-content">
      <header class="page-header">
        <div>
          <h1>新能源动力电池分选质检看板</h1>
          <p class="page-description">今日产出、档位分布与电芯分选结果</p>
        </div>
      </header>

      <section class="cards">
        <article class="card">
          <h2 class="card-label">今日产出量</h2>
          <div class="card-value text-blue">{{ integerFormatter.format(dashboardData.totalOutput) }} <span class="card-unit">个</span></div>
        </article>
        <article class="card">
          <h2 class="card-label">A级占比</h2>
          <div class="card-value text-green">{{ formatPercent(dashboardData.passRate) }}</div>
        </article>
        <article class="card">
          <h2 class="card-label">不良率</h2>
          <div class="card-value text-red">{{ formatPercent(dashboardData.defectRate) }}</div>
        </article>
      </section>

      <section class="panel">
        <div class="panel-header"><h2>档位分布</h2></div>
        <div class="chart-wrapper">
          <div ref="chartRef" class="chart"></div>
          <div v-if="!hasChartData" class="chart-empty">暂无统计数据</div>
        </div>
      </section>

      <section class="panel">
                <div class="panel-header">
          <h2>电芯分选结果明细</h2>
          <div style="display: flex; align-items: center; gap: 12px;">
            <select v-model="selectedGrade" @change="handleGradeChange" class="grade-select">
              <option value="">全部档位</option>
              <option value="A">仅看 A级</option>
              <option value="B">仅看 B级</option>
              <option value="C">仅看 C级</option>
              <option value="REJECT">仅看 废品</option>
            </select>
            <span class="panel-description">共 {{ totalItems }} 条记录</span>
          </div>
        </div>

        <div class="table-wrapper">
          <table>
            <thead>
              <tr>
                <th>电芯条码</th>
                <th class="numeric">放电容量（mAh）</th>
                <th class="numeric">内阻（mΩ）</th>
                <th>分选结果</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in dashboardData.results" :key="row.cellCode">
                <td class="cell-code">{{ row.cellCode }}</td>
                <td class="numeric">{{ row.capacity }}</td>
                <td class="numeric">{{ row.resistance }}</td>
                <td><span class="grade-text" :style="{ color: getGradeColor(row.grade) }">{{ row.grade }}</span></td>
              </tr>
              <tr v-if="dashboardData.results.length === 0">
                <td colspan="4" class="table-empty">暂无数据</td>
              </tr>
            </tbody>
          </table>
        </div>
        
        <!-- ================= 新增：分页控制器 ================= -->
        <div class="pagination">
          <span class="page-info">第 {{ currentPage }} 页 / 共 {{ totalPages }} 页</span>
          <div class="page-buttons">
            <button @click="changePage(-1)" :disabled="currentPage === 1" class="page-btn">上一页</button>
            <button @click="changePage(1)" :disabled="currentPage === totalPages" class="page-btn">下一页</button>
          </div>
        </div>

      </section>
    </div>
  </main>
</template>

<style>
html, body { margin: 0; min-width: 320px; min-height: 100%; }
body { display: block; background: #f3f6fb; }
#app { width: 100%; max-width: none; margin: 0; padding: 0; text-align: left; }
</style>

<style scoped>
.dashboard-page, .dashboard-page * { box-sizing: border-box; }
.dashboard-page { min-height: 100vh; padding: 24px; background: #f3f6fb; color: #1f2937; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Microsoft YaHei', sans-serif; line-height: 1.5; }
.dashboard-content { max-width: 1440px; margin: 0 auto; }
.page-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; margin-bottom: 24px; }
.page-header h1 { margin: 0; font-size: 26px; line-height: 1.4; }
.page-description { margin: 8px 0 0; color: #6b7280; font-size: 14px; }
.cards { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; margin-bottom: 24px; }
.card, .panel { min-width: 0; padding: 20px; border: 1px solid #e5e7eb; border-radius: 12px; background: #fff; box-shadow: 0 2px 8px rgb(0 0 0 / 4%); }
.card-label { margin: 0 0 8px; color: #6b7280; font-size: 14px; font-weight: 500; }
.card-value { font-size: 34px; font-weight: 700; line-height: 1.3; font-variant-numeric: tabular-nums; }
.card-unit { margin-left: 4px; color: #6b7280; font-size: 14px; font-weight: 400; }
.text-blue { color: #2563eb; }
.text-green { color: #047857; }
.text-red { color: #dc2626; }
.panel { margin-bottom: 24px; }
.panel-header { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px 16px; margin-bottom: 16px; }
.panel-header h2 { margin: 0; font-size: 18px; }
.panel-description { color: #6b7280; font-size: 13px; }
.chart-wrapper { position: relative; }
.chart { width: 100%; height: 360px; }
.chart-empty { position: absolute; inset: 0; display: grid; place-items: center; background: #fff; color: #6b7280; font-size: 14px; }
.table-wrapper { overflow-x: auto; }
table { width: 100%; min-width: 640px; border-collapse: collapse; font-size: 14px; }
th, td { padding: 14px 12px; border-bottom: 1px solid #e5e7eb; text-align: left; white-space: nowrap; }
th { background: #f9fafb; color: #4b5563; font-weight: 600; }
.numeric { text-align: right; font-variant-numeric: tabular-nums; }
.cell-code { font-family: Consolas, 'Courier New', monospace; }
.grade-text { font-weight: 700; }
.table-empty { padding: 40px 12px; color: #6b7280; text-align: center; }

/* ================= 新增：下拉框样式 ================= */
.grade-select {
  padding: 6px 12px;
  border: 1px solid #d1d5db;
  border-radius: 6px;
  background-color: #fff;
  color: #374151;
  font-size: 14px;
  cursor: pointer;
  outline: none;
}
.grade-select:focus {
  border-color: #3b82f6;
}

/* ================= 新增：分页样式 ================= */
.pagination { display: flex; justify-content: space-between; align-items: center; margin-top: 20px; padding-top: 16px; border-top: 1px solid #f3f4f6; }
.page-info { color: #6b7280; font-size: 14px; }
.page-buttons { display: flex; gap: 8px; }
.page-btn { padding: 6px 16px; background: #fff; border: 1px solid #d1d5db; border-radius: 6px; color: #374151; cursor: pointer; transition: all 0.2s; font-size: 14px; }
.page-btn:hover:not(:disabled) { background: #f3f4f6; border-color: #9ca3af; }
.page-btn:disabled { background: #f9fafb; color: #d1d5db; cursor: not-allowed; border-color: #e5e7eb; }

@media (max-width: 768px) { .dashboard-page { padding: 16px; } .page-header { flex-direction: column; } .cards { grid-template-columns: 1fr; } }
</style>