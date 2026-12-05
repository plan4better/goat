"""Data management schemas.

This module contains parameter schemas for data management operations like
join operations between datasets.
"""

from enum import StrEnum
from typing import Any, List, Literal, Optional, Self

from pydantic import BaseModel, Field, model_validator

from goatlib.analysis.core.field_names import FieldNaming
from goatlib.analysis.schemas.base import FieldStatistic
from goatlib.analysis.schemas.ui import ui_field


class SpatialRelationshipType(StrEnum):
    """Spatial relationship types for joining features"""

    intersects = "intersects"
    within_distance = "within_distance"
    identical_to = "identical_to"
    completely_contains = "completely_contains"
    completely_within = "completely_within"
    touches = "touches"
    overlaps = "overlaps"
    covers = "covers"
    covered_by = "covered_by"
    disjoint = "disjoint"


class JoinOperationType(StrEnum):
    """Join operation types determining how multiple matches are handled"""

    one_to_one = "one_to_one"
    one_to_many = "one_to_many"


class MultipleMatchingRecordsType(StrEnum):
    """How to handle multiple matching records in one-to-one joins"""

    first_record = "first_record"
    calculate_statistics = "calculate_statistics"
    count_only = "count_only"


class JoinType(StrEnum):
    """Join type determining which records to include in output"""

    inner = "inner"  # Only matching features
    left = "left"  # All target features


class SortOrder(StrEnum):
    """Sort order for selecting first matching record"""

    ascending = "ascending"
    descending = "descending"


class AttributeRelationship(BaseModel):
    """Defines an attribute relationship between target and join layers"""

    # Allow extra fields (frontend adds _id for React keys)
    model_config = {"extra": "ignore"}

    target_field: str = Field(
        ...,
        description="Field name in the target layer for the join relationship",
        json_schema_extra={
            "x-ui": {
                "widget": "field-selector",
                "widget_options": {"source_layer": "target_layer_id"},
            }
        },
    )
    join_field: str = Field(
        ...,
        description="Field name in the join layer for the join relationship",
        json_schema_extra={
            "x-ui": {
                "widget": "field-selector",
                "widget_options": {"source_layer": "join_layer_id"},
            }
        },
    )


class SortConfiguration(BaseModel):
    """Configuration for sorting when selecting first matching record"""

    field: str = Field(
        ..., description="Field name to sort by when selecting first matching record"
    )
    sort_order: SortOrder = Field(
        SortOrder.ascending, description="Sort order for the field"
    )


class JoinParams(BaseModel):
    """
    Parameters for performing join operation between datasets.
    Designed for DuckDB processing engine with GeoParquet data format.
    """

    # Input configuration
    target_path: str = Field(
        ...,
        description="Path to the target GeoParquet file that will have records appended to it",
    )
    join_path: str = Field(
        ...,
        description="Path to the join GeoParquet file whose records will be appended to the target layer",
    )
    output_path: str = Field(
        ..., description="Destination path for the joined output GeoParquet file"
    )

    # Join settings
    use_spatial_relationship: bool = Field(
        False,
        description="Whether to create a spatial join. If false, use_attribute_relationship must be true",
    )
    use_attribute_relationship: bool = Field(
        True,
        description="Whether to create an attribute join. If false, use_spatial_relationship must be true",
    )

    # Spatial relationship configuration
    spatial_relationship: Optional[SpatialRelationshipType] = Field(
        None,
        description="How spatial features are joined to each other. Required when use_spatial_relationship=True",
    )
    distance: Optional[float] = Field(
        None,
        description="Distance for spatial join when spatial_relationship='within_distance'",
        gt=0,
    )
    distance_units: Literal[
        "meters", "kilometers", "feet", "miles", "nautical_miles", "yards"
    ] = Field("meters", description="Units for the distance parameter")

    # Attribute relationship configuration
    attribute_relationships: Optional[List[AttributeRelationship]] = Field(
        None,
        description="List of attribute relationships. Required when use_attribute_relationship=True",
    )

    # Join operation configuration
    join_operation: JoinOperationType = Field(
        JoinOperationType.one_to_one,
        description="How to handle multiple matching features between target and join layers",
    )

    multiple_matching_records: MultipleMatchingRecordsType = Field(
        MultipleMatchingRecordsType.first_record,
        description="How to handle multiple matching records in one-to-one joins",
    )

    # Sorting configuration for first record selection
    sort_configuration: Optional[SortConfiguration] = Field(
        None,
        description="Configuration for sorting when selecting first matching record",
    )

    # Field statistics configuration
    field_statistics: Optional[List[FieldStatistic]] = Field(
        None,
        description="Field statistics to calculate when multiple_matching_records='calculate_statistics'",
    )

    # Join type
    join_type: JoinType = Field(
        JoinType.inner,
        description="Whether to include only matching features (inner) or all target features (left)",
    )

    # Field selection
    join_fields: Optional[List[str]] = Field(
        None,
        description="List of field names from the join layer to add to the output. "
        "``None`` (default, not specified) keeps every join column — i.e. a "
        "regular join. An explicit empty list ``[]`` keeps no join columns "
        "(filter-only / semi-join behavior). A non-empty list keeps only the "
        "listed columns.",
    )

    field_naming: FieldNaming = Field(
        FieldNaming.legacy,
        description="How the join names the fields it adds. ``original`` keeps "
        "each field's name and numbers a name that is taken (``_2``, ``_3``). "
        "``legacy`` prefixes every field with ``join_``, as joins did before.",
    )
    join_fields_prefix: str = Field(
        "",
        description="With ``original`` naming: a short prefix for every field the "
        "join adds. Empty by default.",
    )

    # Output configuration
    output_name: Optional[str] = Field(
        None, description="Optional name for the output dataset"
    )

    @model_validator(mode="after")
    def validate_join_configuration(self: Self) -> Self:
        """Validate the join configuration"""

        # Must use at least one relationship type
        if not self.use_spatial_relationship and not self.use_attribute_relationship:
            raise ValueError(
                "Either use_spatial_relationship or use_attribute_relationship must be enabled"
            )

        # Spatial relationship validation
        if self.use_spatial_relationship:
            if self.spatial_relationship is None:
                raise ValueError(
                    "spatial_relationship is required when use_spatial_relationship=True"
                )

            # Distance is required for within_distance relationship
            if self.spatial_relationship == SpatialRelationshipType.within_distance:
                if self.distance is None:
                    raise ValueError(
                        "distance is required when spatial_relationship='within_distance'"
                    )

        # Attribute relationship validation
        if self.use_attribute_relationship:
            if not self.attribute_relationships:
                raise ValueError(
                    "attribute_relationships is required when use_attribute_relationship=True"
                )

        # One-to-one join specific validations
        if self.join_operation == JoinOperationType.one_to_one:
            if (
                self.multiple_matching_records
                == MultipleMatchingRecordsType.first_record
            ):
                # sort_configuration is now optional - backend will use ROWID for deterministic ordering
                pass

            elif (
                self.multiple_matching_records
                == MultipleMatchingRecordsType.calculate_statistics
            ):
                if not self.field_statistics:
                    raise ValueError(
                        "field_statistics is required when multiple_matching_records='calculate_statistics'"
                    )

        # Sort configuration is only relevant for first_record selection
        if (
            self.sort_configuration is not None
            and self.multiple_matching_records
            != MultipleMatchingRecordsType.first_record
        ):
            raise ValueError(
                "sort_configuration is only applicable when multiple_matching_records='first_record'"
            )

        # Field statistics only relevant for calculate_statistics
        if (
            self.field_statistics is not None
            and self.multiple_matching_records
            != MultipleMatchingRecordsType.calculate_statistics
        ):
            raise ValueError(
                "field_statistics is only applicable when multiple_matching_records='calculate_statistics'"
            )

        # Distance units only relevant when using within_distance
        if (
            self.distance is not None
            and self.spatial_relationship != SpatialRelationshipType.within_distance
        ):
            raise ValueError(
                "distance is only applicable when spatial_relationship='within_distance'"
            )

        return self


class MergeInputLayer(BaseModel):
    """Single merge input layer definition."""

    input_path: str = Field(
        ...,
        description="Layer UUID/path to merge",
        json_schema_extra=ui_field(
            section="input",
            field_order=1,
            widget="layer-selector",
        ),
    )
    input_layer_filter: dict[str, Any] | None = Field(
        None,
        description="Optional CQL2-JSON filter for this input layer",
        json_schema_extra=ui_field(section="input", field_order=2, hidden=True),
    )


class MergeParams(BaseModel):
    """Parameters for merging multiple layers/tables.

    By default, fields with the same name are mapped together into one output
    column, while fields unique to an input are retained and filled with NULL
    for rows from other inputs.
    """

    input_paths: List[MergeInputLayer] = Field(
        ...,
        min_length=2,
        description="List of input layer/table paths to merge. Must be at least 2 inputs.",
    )

    output_path: Optional[str] = Field(
        None,
        description="Output path for merged layer. If None, generates based on first input.",
    )

    output_crs: Optional[str] = Field(
        None,
        description=(
            "Target CRS for output (e.g., 'EPSG:4326'). "
            "If None, uses CRS of first input layer. All layers reprojected to match."
        ),
    )

    add_source_column: bool = Field(
        True,
        description=(
            "If True, adds a 'layer_source' column indicating which input layer "
            "each feature came from (0, 1, 2, etc.)."
        ),
    )

    validate_geometry_types: bool = Field(
        True,
        description=(
            "If True, validates all inputs have compatible geometry types:\n"
            "- All Point/MultiPoint (compatible)\n"
            "- All LineString/MultiLineString (compatible)\n"
            "- All Polygon/MultiPolygon (compatible)\n"
            "If False, allows mixing different types (e.g., Point + Polygon)."
        ),
    )

    promote_to_multi: bool = Field(
        True,
        description=(
            "If True, promotes single-part to multi-part geometries:\n"
            "- Point → MultiPoint\n"
            "- LineString → MultiLineString\n"
            "- Polygon → MultiPolygon\n"
            "Required when merging layers with mixed single/multi geometries."
        ),
    )
