"""指标管理 HTTP 请求与响应模型。"""
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator
from app.core.meta.dimension_dependencies import validate_dimension_dependencies
from app.schemas.metric_decomposition import MetricDecomposition


class MetricFilterItem(BaseModel):
    column: str = Field(description="过滤字段，支持 表名.字段名 或 fact_table 内的字段名")
    operator: str = Field(description="比较运算符，例如 =、!=、IN、BETWEEN")
    value: Any = Field(description="过滤值，由业务人员填写")


class MetricDimensionItem(BaseModel):
    column: str = Field(description="分析维度字段，支持 表名.字段名")
    name: str | None = Field(default=None, description="维度展示名称，可选")
    aliases: list[str] = Field(default_factory=list)
    determines: list[str] = Field(default_factory=list, description="该维度可唯一确定的其他维度完整字段名")


class MetricRequiredRelationItem(BaseModel):
    source_table: str
    source_column: str
    target_table: str
    target_column: str
    operator: str = "="


class MetricImplementationItem(BaseModel):
    """一个逻辑指标下已发布的一个物理计算口径。"""

    implementation_key: str = Field(min_length=1, description="口径稳定标识，例如 order_level")
    description: str = Field(min_length=1, description="业务口径说明")
    grain: str = Field(min_length=1, description="事实粒度，例如 order、order_detail")
    fact_table: str = Field(min_length=1, description="口径事实表")
    measure_column: str = Field(min_length=1, description="口径度量字段")
    aggregation: Literal["SUM", "COUNT", "COUNT_DISTINCT", "AVG", "MIN", "MAX"]
    formula: str = Field(min_length=1, description="计算口径公式")
    supported_dimensions: list[MetricDimensionItem] = Field(default_factory=list)
    time_column: str | None = Field(default=None, description="口径时间字段，支持 table.column")
    filters: list[MetricFilterItem] = Field(default_factory=list)
    required_columns: list[str] = Field(default_factory=list)
    required_relations: list[MetricRequiredRelationItem] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_dimension_dependencies(self):
        validate_dimension_dependencies([item.model_dump() for item in self.supported_dimensions])
        return self


class MetricSubmitRequest(BaseModel):
    """业务人员提交的新指标。提交即发布，但仍会经过系统技术校验。"""

    metric_key: str = Field(min_length=1, description="稳定英文标识，例如 sales_amount")
    name: str = Field(min_length=1, description="中文指标名称，例如 销售额")
    description: str = Field(min_length=1, description="业务口径说明")
    formula: str = Field(min_length=1, description="计算公式")
    fact_table: str = Field(min_length=1, description="主事实表")
    measure_column: str = Field(min_length=1, description="核心度量字段")
    aggregation: Literal["SUM", "COUNT", "COUNT_DISTINCT", "AVG", "MIN", "MAX"]
    time_column: str | None = Field(default=None, description="默认时间字段")
    filters: list[MetricFilterItem] = Field(default_factory=list, description="固定过滤条件")
    alias: list[str] = Field(default_factory=list, description="业务别名")
    dimensions: list[MetricDimensionItem] = Field(default_factory=list, description="可分析维度")
    decomposition: MetricDecomposition | None = Field(default=None, description="可选的结构化分析拆解关系")
    implementations: list[MetricImplementationItem] = Field(
        default_factory=list, description="可选的多计算口径集合"
    )
    default_implementation: str | None = Field(default=None, description="多口径默认实现标识")

    @model_validator(mode="after")
    def check_dependencies(self):
        validate_dimension_dependencies([item.model_dump() for item in self.dimensions])
        keys = [item.implementation_key.strip() for item in self.implementations]
        if len(keys) != len(set(keys)):
            raise ValueError("implementations 中 implementation_key 不能重复")
        if self.implementations:
            if not self.default_implementation:
                raise ValueError("提供 implementations 时必须指定 default_implementation")
            if self.default_implementation not in keys:
                raise ValueError("default_implementation 必须存在于 implementations 中")
        elif self.default_implementation:
            raise ValueError("没有 implementations 时不能指定 default_implementation")
        return self
