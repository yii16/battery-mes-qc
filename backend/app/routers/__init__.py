"""路由包。

A（Vastbase 业务）：base_data / production / dashboard / ai
B（MongoDB 业务）：curves / templates / curve_refs / health
"""

from app.routers import (  # noqa: F401
    ai,
    base_data,
    curves,
    curve_refs,
    dashboard,
    health,
    production,
    templates
)
