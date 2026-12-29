"""Dispose project-owned desktop state when a successfully loaded model replaces it."""
import sys

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog, QMessageBox


VIEW_SETTING_KEYS = (
    'view_extruded', 'show_slabs', 'show_joints', 'show_supports', 'show_loads',
    'show_local_axes', 'show_joint_local_axes', 'show_area_local_axes',
    'show_constraints', 'show_releases', 'load_type_filter',
    'visible_load_patterns', 'show_grid', 'show_ghost_structure', 'show_hinges',
    'show_opensees_sections', 'opensees_section_case',
    'tributary_loads', 'tributary_heatmap', 'tributary_mesh',
)

_PROJECT_DIALOG_NAMES = frozenset((
    'draw_dialog', 'draw_area_dialog', 'draw_link1_dialog', 'draw_link2_dialog',
    'quick_area_dialog', 'cross_brace_dialog', 'beam_col_dialog', 'replicate_dialog', 'move_dialog',
    'divide_frame_dialog', 'restraint_dlg', 'joint_spring_dlg', 'joint_mass_dlg', 'constraint_dlg',
    'joint_load_dlg', 'joint_disp_dlg', 'frame_load_dlg', 'release_dlg', 'axis_dlg',
    'insertion_dlg', 'end_offset_dlg', 'point_load_dlg', 'frame_hinge_dlg',
    'area_insertion_dlg', '_area_uniform_load_dlg', '_area_gravity_load_dlg',
    '_area_mesh_dlg', '_cable_load_dlg', '_sel_by_story_dlg', '_sel_by_area_sec_dlg',
    '_desel_by_area_sec_dlg', '_sel_by_sec_dlg', '_desel_by_sec_dlg',
    'forces_dialog', 'shell_forces_dialog', 'reactions_dialog', '_deformed_dlg', '_plot_functions_dlg',
    '_pushover_dlg', '_os_diag_dlg', '_hinge_results_dlg', '_node_res_dlg',
    '_sec_viewer_dlg', '_solid_analysis_dialog', '_progress_dialog',
    '_view_options_dialog',
    '_staged_results_dlg',
))

_OPTIONAL_DIALOG_NAMES = frozenset((
    'draw_dialog', 'draw_area_dialog', 'draw_link1_dialog', 'draw_link2_dialog',
    'quick_area_dialog', 'cross_brace_dialog', 'beam_col_dialog', 'replicate_dialog', 'move_dialog',
    'divide_frame_dialog', 'forces_dialog', 'shell_forces_dialog', 'reactions_dialog', '_deformed_dlg',
    '_plot_functions_dlg', '_pushover_dlg', '_os_diag_dlg', '_hinge_results_dlg',
    '_node_res_dlg', '_sec_viewer_dlg', '_solid_analysis_dialog', '_progress_dialog',
    '_area_uniform_load_dlg', '_area_gravity_load_dlg',
))


def project_canvases(window):
    """Include the hidden second viewport and optional older 2D view exactly once."""
    canvases = []
    for name in ('canvas', 'canvas2', 'canvas_2d'):
        canvas = getattr(window, name, None)
        if canvas is not None and all(canvas is not item for item in canvases):
            canvases.append(canvas)
    return canvases


def can_change_project(window):
    """Running analyses retain callbacks and ownership of the current project."""
    jobs = [getattr(window, name, None) for name in ('worker', '_buckling_thread')]
    solid_dialog = getattr(window, '_solid_analysis_dialog', None)
    if solid_dialog is not None:
        jobs.append(getattr(solid_dialog, 'worker', None))
    if any(job is not None and job.isRunning() for job in jobs):
        QMessageBox.information(
            window, 'Analysis in progress',
            'Finish or stop the analysis before changing projects.',
        )
        return False
    return True


def apply_project_view_settings(window, settings):
    """Restore saved graphics without retaining the previous file's view flags."""
    graphics = window.graphics_settings
    preserved = {key: value for key, value in graphics.items()
                 if key in ('msaa_level', 'background_color', 'edge_color',
                            'shell_edge_color', 'ui_theme', 'extrude_opacity',
                            'fxaa_strength', 'glass_strength', 'glass_transparency',
                            'ui_animations')
                 or key.startswith('crosshair_')}
    for key in VIEW_SETTING_KEYS:
        graphics.pop(key, None)
    graphics.update(settings or {})
    graphics.update(preserved)
    # Antialiasing is an app preference derived from msaa_level; old .mf files
    # may carry a stale "antialias": false that must never override it.
    try:
        graphics['antialias'] = int(graphics.get('msaa_level', 1)) > 0
    except (TypeError, ValueError):
        graphics['antialias'] = True
    window._apply_canvas_view_settings(graphics)
    window.update_graphics_settings(graphics)


def clear_project_session(window):
    """Clear old model references, cached choices and picking state before adoption.

    Call only once the candidate is ready and running-analysis guards have passed.
    Numerical result/animation disposal remains in MainWindow's existing purge.
    """
    old_model = getattr(window, 'model', None)
    worker = getattr(window, 'worker', None)
    if worker is not None:
        callback = getattr(window, 'finish_analysis_sequence', None)
        if callback is not None:
            try:
                worker.signal_finished.disconnect(callback)
            except (TypeError, RuntimeError):
                pass
        # The switch guard excludes running processes; cancel also suppresses
        # a QProcess completion that has not yet reached the desktop signal.
        worker.cancel()
        worker.deleteLater()
        window.worker = None
    buckling = getattr(window, '_buckling_thread', None)
    if buckling is not None:
        try:
            buckling.finished.disconnect()
        except (TypeError, RuntimeError):
            pass
        buckling.deleteLater()
        window._buckling_thread = None
    teardown = getattr(window, '_teardown_ltha_playback', None)
    if teardown is not None:
        teardown()
    # These dialog classes cache result paths/cases even after an instance closes.
    for module_name, class_name in (
        ('app.dialogs.display_forces_dialog', 'DisplayForcesDialog'),
        ('app.dialogs.display_reactions_dialog', 'DisplayReactionsDialog'),
    ):
        module = sys.modules.get(module_name)
        if module is not None:
            getattr(module, class_name).last_settings = {}
    generator = getattr(window, '_tributary_generator', None)
    if generator is not None:
        for signal_name, callback_name in (
            ('signal_redraw_requested', '_on_tributary_update_received'),
            ('signal_all_loads_ready', '_continue_analysis_after_loads'),
        ):
            callback = getattr(window, callback_name, None)
            if callback is not None:
                try:
                    getattr(generator, signal_name).disconnect(callback)
                except (TypeError, RuntimeError):
                    pass
        # Workers own their original generator/model until completion.
        delattr(window, '_tributary_generator')

    disposed = set()
    for name, value in list(vars(window).items()):
        if not isinstance(value, QDialog):
            continue
        if name not in _PROJECT_DIALOG_NAMES and not (
                old_model is not None and getattr(value, 'model', None) is old_model):
            continue
        if id(value) not in disposed:
            disposed.add(id(value))
            try:
                if name == '_progress_dialog' and not getattr(value, '_done', True):
                    value.abort()
                value.close()
                value.deleteLater()
            except RuntimeError:
                pass
        if name in _OPTIONAL_DIALOG_NAMES:
            setattr(window, name, None)
        else:
            delattr(window, name)
    # Nonmodal inspectors opened from context menus have Qt ownership but no
    # MainWindow attribute (for example the free body diagram viewer).
    for dialog in window.findChildren(QDialog):
        if id(dialog) in disposed or old_model is None:
            continue
        if getattr(dialog, 'model', None) is old_model:
            try:
                dialog.close()
                dialog.deleteLater()
            except RuntimeError:
                pass
    window._hidden_dialogs = []
    tree = getattr(window, 'model_tree', None)
    search = getattr(tree, 'search_box', None)
    if search is not None:
        search.clear()
    sound = getattr(window, 'sound_effect', None)
    if sound is not None:
        sound.stop()

    for name in ('selected_ids', 'selected_node_ids', 'selected_area_ids',
                 'selected_link_ids', 'selected_tendon_ids', 'selected_cable_ids'):
        setattr(window, name, [])
    for name in ('draw_mode_active', 'draw_area_mode_active', 'draw_link1_mode_active',
                 'draw_link2_mode_active', 'quick_area_mode_active',
                 'cross_brace_mode_active', 'beam_col_mode_active', 'picking_replicate',
                 'picking_move'):
        setattr(window, name, False)
    window.draw_start_node = None
    window.replicate_p1 = None
    window.move_p1 = None
    window._current_area_nodes = []
    window._pending_analysis_args = None
    window._view_overrides = {}
    window._last_force_diagram_settings = {}
    window._pending_force_result_load = None
    window._force_result_request_token = getattr(window, '_force_result_request_token', 0) + 1
    window._analysis_result_metadata_model = None
    cache = getattr(window, '_analysis_result_metadata_cache', None)
    if cache is not None:
        cache.clear()
    window._solver_mesh_ctx = None
    window.solver_input_path = None
    window.solver_output_path = None
    window.last_run_mode = None
    window._project_session_token = getattr(window, '_project_session_token', 0) + 1
    window._loads_only_refresh = False
    window._supports_only_refresh = False

    for canvas in project_canvases(window):
        for name in ('selected_element_ids', 'selected_node_ids', 'selected_area_ids',
                     'selected_link_ids', 'selected_tendon_ids', 'selected_cable_ids'):
            setattr(canvas, name, [])
        for name in ('snapping_enabled', 'cross_brace_mode', 'beam_col_mode',
                     'quick_area_mode', 'single_use_pan_active'):
            setattr(canvas, name, False)
        for name in ('_draw_start', '_brace_hover_cell', '_beam_col_hover_seg',
                     '_quick_area_hover_cell', 'active_view_plane', 'current_hover_data',
                     'hovered_node_id', 'hovered_elem_id', 'hovered_area_id',
                     'hovered_link_id', 'hovered_tendon_id', 'hovered_cable_id',
                     '_live_model', '_last_draw_model', '_zoom_coord_cache', '_bbox_cache',
                     '_area_geom_cache', '_boundary_node_cache', '_snap_extra_key',
                     '_snap_screen_xy', '_zoom_hit_cache', '_last_support_rebuild_scale'):
            setattr(canvas, name, None)
        canvas.current_model = None
        canvas._view_mode = '3D'
        canvas._grid_index = 0
        canvas._plane_state = 0
        canvas._sel_extra_ids = set()
        canvas.deflection_cache = {}
        canvas._node_screen_cache = {}
        for name in ('clear_hover_popup', 'hide_preview_line', 'hide_quick_area_preview',
                     'hide_area_preview', 'hide_inspection_dot', 'clear_linked_view_plane'):
            callback = getattr(canvas, name, None)
            if callback is not None:
                callback()
        for name in ('snap_ring', 'snap_dot', '_brace_prev_x1', '_brace_prev_x2',
                     '_brace_prev_border', '_beam_col_prev_line'):
            item = getattr(canvas, name, None)
            if item is not None:
                item.setVisible(False)
        canvas.setCursor(Qt.CursorShape.ArrowCursor)

    for name in ('act_draw_frame', 'act_draw_area', 'act_draw_link1', 'act_draw_link2',
                 'act_quick_area', 'act_quick_brace', 'act_quick_beam', 'btn_pan'):
        action = getattr(window, name, None)
        if action is not None:
            action.setChecked(False)
    select = getattr(window, 'act_select', None)
    if select is not None:
        select.setChecked(True)
    for axis in ('XY', 'XZ', 'YZ'):
        button = getattr(window, f'btn_{axis.lower()}', None)
        if button is not None:
            button.setChecked(False)
            window._set_plane_button_state(axis, 0)

    controller = getattr(window, '_history_controller', None)
    if controller is not None and not getattr(controller, '_restoring', False):
        controller.reset()
