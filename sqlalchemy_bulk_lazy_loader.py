"""
Bulk Lazy Loader for SQLAlchemy 2.0

Ported from sqlalchemy-bulk-lazy-loader (0.10.0) to work with SQLAlchemy 2.0.
Original: https://github.com/operator/sqlalchemy_bulk_lazy_loader

When a relationship with lazy="bulk" is accessed on one model, this loader
finds ALL other loaded models of the same type in the session and batch-loads
the relationship for all of them in a single IN query. This avoids N+1 queries
while keeping lazy loading semantics (only loads what you access).
"""

from sqlalchemy import Column, inspect, util
from sqlalchemy.orm import RelationshipProperty, attributes, interfaces, strategy_options
from sqlalchemy.orm.strategies import LazyLoader
from sqlalchemy.sql import operators
from sqlalchemy.sql.elements import BinaryExpression, BindParameter, BooleanClauseList


class UnsupportedRelationError(Exception):
    """Error to use if a relationship can't be loaded by this lazy loader"""


class BulkLazyLoader(LazyLoader):
    def __init__(self, parent, strategy_key):
        super().__init__(parent, strategy_key)
        criterion, param_keys = self._simple_lazy_clause
        self._criterion = criterion
        self._join_col = self._get_join_col_from_criterion(criterion)
        self._validate_relation()
        param_key = param_keys[0]
        self._ident = param_key[1]

    @classmethod
    def register_loader(cls):
        """Call before defining any mappers to make this loader available with lazy='bulk'"""
        decorator = RelationshipProperty.strategy_for(lazy="bulk")
        decorator(cls)

    def _get_join_col_from_criterion(self, criterion, reverse=False):
        """
        Criterion is the filter clause used by the LazyLoader base class.
        It's of the form `:param = Model.column_id`.
        This extracts the Model.column_id so we can make our own
        `Model.column_id IN :param` bulk query.
        """
        if isinstance(criterion, BooleanClauseList):
            for clause in criterion.clauses:
                col = self._get_join_col_from_criterion(clause)
                if col is not None:
                    return col
        elif isinstance(criterion, BinaryExpression):
            if isinstance(criterion.left, Column) and isinstance(criterion.right, BindParameter):
                return criterion.left
            elif isinstance(criterion.right, Column) and isinstance(criterion.left, BindParameter):
                return criterion.right
        return None

    def _clause_has_no_parameters(self, clause):
        return not isinstance(clause.left, BindParameter) and not isinstance(
            clause.right, BindParameter
        )

    def _get_similar_unpopulated_models(self, model, session):
        """
        Find all other models of this class in the session that also need
        this relationship lazy-loaded.
        """
        model_class = model.__class__
        similar_models = []
        for possible_model in session.identity_map.values():
            is_same_class = isinstance(possible_model, model_class)
            is_not_new = possible_model not in session.new
            if (
                is_same_class
                and is_not_new
                and self.key not in attributes.instance_dict(possible_model)
            ):
                similar_models.append(possible_model)
        return similar_models

    def _get_model_value(self, model, mapper, col, passive):
        state = inspect(model)
        dict_ = attributes.instance_dict(model)

        if passive & attributes.INIT_OK:
            passive ^= attributes.INIT_OK

        if passive and passive & attributes.LOAD_AGAINST_COMMITTED:
            return mapper._get_committed_state_attr_by_column(state, dict_, col, passive)
        return mapper._get_state_attr_by_column(state, dict_, col, passive)

    def _extract_non_list_result(self, result):
        l = len(result)
        if l:
            if l > 1:
                util.warn(
                    "Multiple rows returned with "
                    "uselist=False for lazily-loaded attribute '%s' "
                    % self.parent_property
                )
            return result[0]
        else:
            return None

    def _set_results_on_models(
        self, param_value_to_results, param_value_to_models, current_model
    ):
        current_model_result = None
        for value, models in param_value_to_models.items():
            for model in models:
                result = param_value_to_results.get(value, [])
                result = result[:]
                if not self.uselist:
                    result = self._extract_non_list_result(result)
                if model == current_model:
                    current_model_result = result
                attributes.set_committed_value(model, self.key, result)
        return current_model_result

    def _unsupported_relation(self):
        model_name = self.parent_property.parent.class_.__name__
        error_msg = (
            "BulkLazyLoader {}.{}: ".format(model_name, self.key)
            + "Only simple relations on 1 primary key and without custom joins are supported"
        )
        raise UnsupportedRelationError(error_msg)

    def _validate_relation(self):
        criterion, param_keys = self._simple_lazy_clause
        if self.parent_property.secondary is None:
            if not isinstance(criterion, BinaryExpression):
                self._unsupported_relation()
        else:
            if not isinstance(criterion, BooleanClauseList):
                self._unsupported_relation()
            if criterion.operator is not operators.and_:
                self._unsupported_relation()
            for clause in criterion.clauses:
                if not isinstance(clause, BinaryExpression):
                    self._unsupported_relation()

        if self._join_col is None:
            self._unsupported_relation()

        if len(param_keys) != 1:
            self._unsupported_relation()

        key, ident, value = param_keys[0]
        if value is not None or ident is None:
            self._unsupported_relation()

    def _emit_lazyload(
        self,
        session,
        state,
        primary_key_identity,
        passive,
        loadopt,
        extra_criteria,
        extra_options,
        alternate_effective_path,
        execution_options,
    ):
        """
        Override of LazyLoader._emit_lazyload that batches the query for all
        similar models in the session using IN instead of =.
        """
        # Use session.query (legacy API, still supported in SA 2.0) for
        # simplicity. This avoids reimplementing all the compile state logic.
        q = session.query(self.mapper, self._join_col)

        if self.parent_property.secondary is not None:
            q = q.select_from(self.mapper, self.parent_property.secondary)

        q = q._with_invoke_all_eagers(False)

        if passive & attributes.NO_AUTOFLUSH:
            q = q.autoflush(False)

        if self.parent_property.order_by:
            q = q.order_by(*util.to_list(self.parent_property.order_by))

        for rev in self.parent_property._reverse_property:
            if (
                rev.direction is interfaces.MANYTOONE
                and rev._use_get
                and not isinstance(rev.strategy, LazyLoader)
            ):
                q = q.options(
                    strategy_options.Load._construct_for_existing_path(
                        q._compile_options._current_path[rev.parent]
                    ).lazyload(rev)
                )

        # --- Bulk logic: find all similar models and batch load ---
        parent_mapper = self.parent_property.parent
        current_model = state.obj()
        similar_models = self._get_similar_unpopulated_models(current_model, session)
        param_value_to_models: dict = {}
        param_values: set = set()
        for model in similar_models:
            value = self._get_model_value(
                model, col=self._ident, mapper=parent_mapper, passive=passive
            )
            param_value_to_models.setdefault(value, []).append(model)
            param_values.add(value)

        if self.parent_property.secondary is not None:
            for clause in self._criterion.clauses:
                if self._clause_has_no_parameters(clause):
                    q = q.filter(clause)

        # Core change: IN query instead of = query
        q = q.filter(self._join_col.in_(param_values))
        results = q.all()

        param_value_to_results: dict = {}
        for result in results:
            (result_model, join_col_value) = result
            param_value_to_results.setdefault(join_col_value, []).append(result_model)

        current_model_result = self._set_results_on_models(
            param_value_to_results, param_value_to_models, current_model
        )
        return current_model_result
