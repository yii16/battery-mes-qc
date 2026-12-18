import axios from 'axios'

export const http = axios.create({
  baseURL: import.meta.env.VITE_API_BASE_URL || '/api',
  timeout: 30000,
})

let currentUser = localStorage.getItem('userId') || 'USER-001'

export function setCurrentUser(id) {
  currentUser = id
  localStorage.setItem('userId', id)
}

export function getCurrentUser() {
  return currentUser
}

export class ApiError extends Error {
  constructor(message, code, status, details) {
    super(message)
    this.name = 'ApiError'
    this.code = code
    this.status = status
    this.details = details
  }
}

http.interceptors.request.use((config) => {
  if (currentUser) config.headers['X-User-Id'] = currentUser
  return config
})

http.interceptors.response.use(
  (res) => {
    const body = res.data
    if (body && body.code !== 200) {
      throw new ApiError(body.msg || '请求失败', body.code, res.status, body.details)
    }
    return body?.data
  },
  (err) => {
    const body = err.response?.data
    const fallback = err.code === 'ECONNABORTED'
      ? '请求超时，请稍后重试'
      : '无法连接后端服务，请确认后端已启动'
    throw new ApiError(body?.msg || fallback, body?.code, err.response?.status, body?.details)
  }
)