/* ---------- Advanced & BEV Settings logic ---------- */
const shapeInputs = {
    lane_mode: document.getElementById('lane_roi_mode'),
    rl_factor: document.getElementById('rl_factor'),
    ll_factor: document.getElementById('ll_factor'),
    cw_trap_mode: document.getElementById('cw_trap_mode'),
    cw_factor: document.getElementById('cw_factor'),
    st_trap_mode: document.getElementById('st_trap_mode'),
    st_factor: document.getElementById('st_factor'),
    obj_trap_mode: document.getElementById('obj_trap_mode'),
    obj_factor: document.getElementById('obj_factor'),
    rl_val: document.getElementById('rl_factor_val'),
    ll_val: document.getElementById('ll_factor_val'),
    cw_val: document.getElementById('cw_factor_val'),
    st_val: document.getElementById('st_factor_val'),
    obj_val: document.getElementById('obj_factor_val'),
    use_bev: document.getElementById('use_bev_toggle'),
    bev_tl_x: document.getElementById('BEV_SRC_TL_X'),
    bev_tl_y: document.getElementById('BEV_SRC_TL_Y'),
    bev_tr_x: document.getElementById('BEV_SRC_TR_X'),
    bev_tr_y: document.getElementById('BEV_SRC_TR_Y'),
    bev_br_x: document.getElementById('BEV_SRC_BR_X'),
    bev_br_y: document.getElementById('BEV_SRC_BR_Y'),
    bev_bl_x: document.getElementById('BEV_SRC_BL_X'),
    bev_bl_y: document.getElementById('BEV_SRC_BL_Y')
};

function updateShapeUIFromData() {
    shapeInputs.lane_mode.value = advanced.LANE_ROI_MODE || 'rectangle';
    shapeInputs.rl_factor.value = advanced.RL_TOP_WIDTH_FACTOR;
    shapeInputs.ll_factor.value = advanced.LL_TOP_WIDTH_FACTOR;
    shapeInputs.cw_trap_mode.checked = advanced.CW_TRAPEZOID_MODE;
    shapeInputs.cw_factor.value = advanced.CW_TOP_WIDTH_FACTOR;
    shapeInputs.st_trap_mode.checked = advanced.ST_TRAPEZOID_MODE;
    shapeInputs.st_factor.value = advanced.ST_TOP_WIDTH_FACTOR;
    shapeInputs.obj_trap_mode.checked = advanced.OBJ_TRAPEZOID_MODE;
    shapeInputs.obj_factor.value = advanced.OBJ_TOP_WIDTH_FACTOR;
    
    shapeInputs.rl_val.textContent = parseFloat(advanced.RL_TOP_WIDTH_FACTOR).toFixed(2);
    shapeInputs.ll_val.textContent = parseFloat(advanced.LL_TOP_WIDTH_FACTOR).toFixed(2);
    shapeInputs.cw_val.textContent = parseFloat(advanced.CW_TOP_WIDTH_FACTOR).toFixed(2);
    shapeInputs.st_val.textContent = parseFloat(advanced.ST_TOP_WIDTH_FACTOR).toFixed(2);
    shapeInputs.obj_val.textContent = parseFloat(advanced.OBJ_TOP_WIDTH_FACTOR).toFixed(2);
    
    shapeInputs.use_bev.checked = advanced.USE_BEV;
    shapeInputs.bev_tl_x.value = advanced.BEV_SRC_TL_X.toFixed(3);
    shapeInputs.bev_tl_y.value = advanced.BEV_SRC_TL_Y.toFixed(3);
    shapeInputs.bev_tr_x.value = advanced.BEV_SRC_TR_X.toFixed(3);
    shapeInputs.bev_tr_y.value = advanced.BEV_SRC_TR_Y.toFixed(3);
    shapeInputs.bev_br_x.value = advanced.BEV_SRC_BR_X.toFixed(3);
    shapeInputs.bev_br_y.value = advanced.BEV_SRC_BR_Y.toFixed(3);
    shapeInputs.bev_bl_x.value = advanced.BEV_SRC_BL_X.toFixed(3);
    shapeInputs.bev_bl_y.value = advanced.BEV_SRC_BL_Y.toFixed(3);

    drawOverlays();
}

function handleShapeSlider() {
    advanced.LANE_ROI_MODE = shapeInputs.lane_mode.value;
    advanced.RL_TOP_WIDTH_FACTOR = parseFloat(shapeInputs.rl_factor.value);
    advanced.LL_TOP_WIDTH_FACTOR = parseFloat(shapeInputs.ll_factor.value);
    advanced.CW_TRAPEZOID_MODE = shapeInputs.cw_trap_mode.checked;
    advanced.CW_TOP_WIDTH_FACTOR = parseFloat(shapeInputs.cw_factor.value);
    advanced.ST_TRAPEZOID_MODE = shapeInputs.st_trap_mode.checked;
    advanced.ST_TOP_WIDTH_FACTOR = parseFloat(shapeInputs.st_factor.value);
    advanced.OBJ_TRAPEZOID_MODE = shapeInputs.obj_trap_mode.checked;
    advanced.OBJ_TOP_WIDTH_FACTOR = parseFloat(shapeInputs.obj_factor.value);
    
    shapeInputs.rl_val.textContent = advanced.RL_TOP_WIDTH_FACTOR.toFixed(2);
    shapeInputs.ll_val.textContent = advanced.LL_TOP_WIDTH_FACTOR.toFixed(2);
    shapeInputs.cw_val.textContent = advanced.CW_TOP_WIDTH_FACTOR.toFixed(2);
    shapeInputs.st_val.textContent = advanced.ST_TOP_WIDTH_FACTOR.toFixed(2);
    shapeInputs.obj_val.textContent = advanced.OBJ_TOP_WIDTH_FACTOR.toFixed(2);
    drawOverlays();
}

['input', 'change'].forEach(evt => {
    shapeInputs.lane_mode.addEventListener(evt, handleShapeSlider);
    shapeInputs.rl_factor.addEventListener(evt, handleShapeSlider);
    shapeInputs.ll_factor.addEventListener(evt, handleShapeSlider);
    shapeInputs.cw_trap_mode.addEventListener(evt, handleShapeSlider);
    shapeInputs.cw_factor.addEventListener(evt, handleShapeSlider);
    shapeInputs.st_trap_mode.addEventListener(evt, handleShapeSlider);
    shapeInputs.st_factor.addEventListener(evt, handleShapeSlider);
    shapeInputs.obj_trap_mode.addEventListener(evt, handleShapeSlider);
    shapeInputs.obj_factor.addEventListener(evt, handleShapeSlider);
});

shapeInputs.use_bev.addEventListener('change', (e) => {
    sendAdvanced({ USE_BEV: e.target.checked });
});

document.getElementById('confirm_bev_inputs').addEventListener('click', () => {
    sendAdvanced({
        BEV_SRC_TL_X: parseFloat(shapeInputs.bev_tl_x.value) || 0,
        BEV_SRC_TL_Y: parseFloat(shapeInputs.bev_tl_y.value) || 0,
        BEV_SRC_TR_X: parseFloat(shapeInputs.bev_tr_x.value) || 0,
        BEV_SRC_TR_Y: parseFloat(shapeInputs.bev_tr_y.value) || 0,
        BEV_SRC_BR_X: parseFloat(shapeInputs.bev_br_x.value) || 0,
        BEV_SRC_BR_Y: parseFloat(shapeInputs.bev_br_y.value) || 0,
        BEV_SRC_BL_X: parseFloat(shapeInputs.bev_bl_x.value) || 0,
        BEV_SRC_BL_Y: parseFloat(shapeInputs.bev_bl_y.value) || 0
    });
});

document.getElementById('confirm_shape').addEventListener('click', ()=>{
    sendAdvanced({
        LANE_ROI_MODE: advanced.LANE_ROI_MODE,
        RL_TOP_WIDTH_FACTOR: advanced.RL_TOP_WIDTH_FACTOR,
        LL_TOP_WIDTH_FACTOR: advanced.LL_TOP_WIDTH_FACTOR,
        CW_TRAPEZOID_MODE: advanced.CW_TRAPEZOID_MODE,
        CW_TOP_WIDTH_FACTOR: advanced.CW_TOP_WIDTH_FACTOR,
        ST_TRAPEZOID_MODE: advanced.ST_TRAPEZOID_MODE,
        ST_TOP_WIDTH_FACTOR: advanced.ST_TOP_WIDTH_FACTOR,
        OBJ_TRAPEZOID_MODE: advanced.OBJ_TRAPEZOID_MODE,
        OBJ_TOP_WIDTH_FACTOR: advanced.OBJ_TOP_WIDTH_FACTOR
    });
});

/* ---------- Manual Box inputs ---------- */
function updateInputsFromValues(){
    inputsContainer.querySelectorAll('input').forEach(input=>{
        const name = input.name;
        if(values[name]!==undefined && !roiDirtyFields.has(name) && document.activeElement!==input) input.value = round01(values[name]).toFixed(2);
    });
}
document.querySelectorAll('.btn-inc').forEach(btn=>{
    btn.addEventListener('click', ()=>{
        if(!syncActive) return showToast('Requests are stopped!');
        const v = btn.dataset.var;
        const d = parseFloat(btn.dataset.delta);
        const input = inputsContainer.querySelector(`input[name="${v}"]`);
        let val = parseFloat(input.value)||0;
        val = clamp01(round01(val + d));
        input.value = val.toFixed(2);
        debounceSendSingle(v, val);
    });
});
function debounceSendSingle(name, val){
    if(debounceTimers[name]) clearTimeout(debounceTimers[name]);
    debounceTimers[name] = setTimeout(()=>{ sendUpdate({[name]:val}); }, 250);
}
inputsContainer.querySelectorAll('input').forEach(input=>{
    input.addEventListener('input', e=>{
        if(!syncActive) return;
        const name = e.target.name;
        let v = parseFloat(e.target.value);
        if(isNaN(v)) return;
        roiDirtyFields.add(name);
        roiEditVersions[name] = (roiEditVersions[name] || 0) + 1;
        v = clamp01(round01(v));
        values[name]=v;
        debounceSendSingle(name, v);
        drawOverlays();
    });
});
function sendUpdate(data){
    if(!syncActive) return;
    const editVersions = Object.create(null);
    Object.keys(data).forEach(name => { editVersions[name] = roiEditVersions[name] || 0; });
    recordApiEvent('info','Saving ROI/config fields: '+Object.keys(data).join(', '));
    fetch('/update_conf',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)})
        .then(async r => {
            const result = await r.json().catch(() => ({}));
            if(!r.ok) throw new Error(result.message || 'HTTP ' + r.status);
            return result;
        })
        .then(j=>{
            if(j && j.values){
                Object.keys(data).forEach(name => {
                    if((roiEditVersions[name] || 0) === editVersions[name]) roiDirtyFields.delete(name);
                });
                values = j.values;
                updateInputsFromValues(); drawOverlays();
                if(window.syncPropertiesSelection)window.syncPropertiesSelection(document.getElementById('prop_target').value);
                showToast('Base Updated');
            } else {
                showToast((j && j.message) || 'Could not update base settings');
            }
        })
        .catch(err => {
            recordApiEvent('error', 'Failed to update base settings: ' + err.message);
            console.error('Failed to update base settings:', err);
            showToast('Settings update failed: ' + err.message);
        });
}

/* ---------- Stream API Actions ---------- */
document.getElementById('refresh_vals').addEventListener('click', ()=>{
    if(!syncActive) return showToast('Requests are stopped!');
    fetchDashboardJson('/get_values').then(j=>{ if(j && j.values){ values=j.values; updateInputsFromValues(); drawOverlays(); }});
    loadAdvanced();
});
document.getElementById('clear_selection').addEventListener('click',()=>{select.value='NONE';selectedVar='NONE';markerHighlight=null;document.getElementById('prop_target').value='NONE';if(window.syncPropertiesSelection)window.syncPropertiesSelection('NONE');renderWorkspaceCanvas();});

/* ---------- Dashboard request lifecycle (robot RUN_LVL is unchanged) ---------- */
const stopAllBtn = document.getElementById('stop_all_btn');
function setDashboardRequestsActive(enabled, options) {
    const settings = options || {};
    const wasActive = !!syncActive;
    syncActive = !!enabled;
    if(syncActive && !wasActive) {
        // A manual pause stops all probes. Clear the old result and bypass any
        // pre-pause retry delay so resume performs a fresh connection check.
        dashboardApiOnline = true;
        dashboardApiFailureCount = 0;
        dashboardApiRetryAt = 0;
        dashboardApiProbeInFlight = false;
        dashboardApiLastAttemptAt = 0;
        dashboardApiLastSuccessAt = 0;
    }
    updateDashboardConnectionBadge();
    if (!syncActive) {
        clearInterval(fetchFrameTimer);fetchFrameTimer = null;
        clearInterval(valUpdateTimer);valUpdateTimer = null;
        clearInterval(healthUpdateTimer);healthUpdateTimer = null;
        clearInterval(arduinoUpdateTimer);arduinoUpdateTimer = null;
        if (typeof window.stopStreamFrameRequests === 'function') window.stopStreamFrameRequests();
        if (typeof window.setStreamExtensionPollingEnabled === 'function') window.setStreamExtensionPollingEnabled(false);
        updateFrameModeText();
        if (settings.silent !== true) showToast('Dashboard polling paused; robot motion is unchanged');
    } else {
        if (typeof window.setStreamExtensionPollingEnabled === 'function') window.setStreamExtensionPollingEnabled(true);
        startFrameLoop();
        if (!valUpdateTimer) valUpdateTimer = setInterval(fetchValuesLoop, 8000);
        if (!healthUpdateTimer) healthUpdateTimer = setInterval(updateHealth, 2000);
        if (!arduinoUpdateTimer) arduinoUpdateTimer = setInterval(updateArduinoOutput, 3000);
        fetchValuesLoop();updateHealth();updateArduinoOutput();updateFrameModeText();
        if (settings.silent !== true) showToast('Dashboard polling resumed; robot run state is unchanged');
    }
    if (stopAllBtn) {
        stopAllBtn.textContent = syncActive ? 'Pause Dashboard Requests' : 'Resume Dashboard Requests';
        stopAllBtn.style.background = syncActive ? '#ef4444' : '#22c55e';
    }
}
let settingsPauseRestore = null;
window.setDashboardRequestsActive = setDashboardRequestsActive;
window.pauseStreamDashboardForSettings = function () {
    if (settingsPauseRestore !== null) return;
    settingsPauseRestore = !!syncActive;
    if (settingsPauseRestore) setDashboardRequestsActive(false, {silent:true});
};
window.resumeStreamDashboardForSettings = function () {
    const shouldResume = settingsPauseRestore === true;
    settingsPauseRestore = null;
    if (shouldResume && !syncActive) setDashboardRequestsActive(true, {silent:true});
};
if (stopAllBtn) stopAllBtn.addEventListener('click', () => setDashboardRequestsActive(!syncActive));

/* ---------- Advanced API Sync ---------- */
const advInputs = {
    lane_threshold: document.getElementById('lane_threshold'),
    cross_thresh: document.getElementById('cross_thresh'),
    cross_sleep: document.getElementById('crosswalk_sleep'),
    cross_thresh_spend: document.getElementById('crosswalk_thresh_spend'),
    read_sign_thresh: document.getElementById('read_sign_threshold'),
    turn_right: document.getElementById('turn_right'),
    turn_left: document.getElementById('turn_left'),
    straight: document.getElementById('straight'),
    stop_lvl: document.getElementById('stop_lvl'),
    with_sign: document.getElementById('with_sign'),
    with_apriltag: document.getElementById('with_apriltag')
};

function loadAdvanced(){
    if(!syncActive) return Promise.resolve();
    return fetchDashboardJson('/get_advanced').then(j=>{
        if(j && j.advanced){
            advanced = j.advanced;
            advInputs.lane_threshold.value = advanced.LANE_THRESHOLD;
            const visionLaneThreshold = document.getElementById('wb_lane_threshold');
            if(visionLaneThreshold) visionLaneThreshold.value = String(advanced.LANE_THRESHOLD);
            advInputs.cross_thresh.value = advanced.CROSSWALK_THRESHOLD;
            advInputs.cross_sleep.value = advanced.CROSSWALK_SLEEP;
            advInputs.cross_thresh_spend.value = advanced.CROSSWALK_THRESH_SPEND;
            advInputs.read_sign_thresh.value = advanced.READ_SIGN_THRESHOLD;
            advInputs.turn_right.value = advanced.TURN_RIGHT;
            advInputs.turn_left.value = advanced.TURN_LEFT;
            advInputs.straight.value = advanced.STRAIGHT;
            advInputs.stop_lvl.value = advanced.STOP;
            advInputs.with_sign.checked = advanced.WITH_SIGN;
            advInputs.with_apriltag.checked = advanced.WITH_APRILTAG;

            // Settings Center baselines must be captured after /get_advanced has
            // populated the inputs; its DOMContentLoaded handler runs before this fetch resolves.
            const motionFields = [
                ['ext_motion_speed', 'SPEED'],
                ['ext_motion_hardcode_speed', 'HARDCODE_SPEED'],
                ['ext_lane_loss_recovery_pulses', 'LANE_LOSS_RECOVERY_PULSES'],
                ['ext_lane_loss_recovery_speed', 'LANE_LOSS_RECOVERY_SPEED'],
                ['ext_lane_loss_recovery_no_progress', 'LANE_LOSS_RECOVERY_NO_PROGRESS_TIMEOUT_S'],
                ['ext_lane_loss_recovery_max_duration', 'LANE_LOSS_RECOVERY_MAX_DURATION_S'],
                ['ext_motion_hardcode_speed_legacy', 'HARDCODE_SPEED'],
                ['ext_servo_center', 'SERVO_CENTER'],
                ['ext_servo_direction', 'SERVO_DIRECTION'],
                ['ext_servo_direction_legacy', 'SERVO_DIRECTION']
            ];
            motionFields.forEach(function (pair) {
                const input = document.getElementById(pair[0]);
                if (input && advanced[pair[1]] != null) input.value = String(advanced[pair[1]]);
            });
            const laneLossEnabled = document.getElementById('ext_lane_loss_recovery_enabled');
            if (laneLossEnabled) laneLossEnabled.checked = !!advanced.LANE_LOSS_PULSE_RECOVERY_ENABLED;
            updateShapeUIFromData();
            if (typeof window.captureRobotSettingsSavedValues === 'function') {
                window.captureRobotSettingsSavedValues(
                    ['crosswalk', 'signs', 'motion-speed', 'motion-hardcode', 'motion-servo', 'motion-lane-loss'],
                    true
                );
            }
            if (typeof window.refreshRobotSettingsDirtyState === 'function') {
                window.refreshRobotSettingsDirtyState();
            }
        }
    });
}

/* ---------- Color & Vis Listeners ---------- */
['vis_rl','vis_ll','vis_cw','vis_st','vis_obj','vis_ml','vis_mr','vis_bev'].forEach(id => {
    document.getElementById(id).addEventListener('change', (e) => {
        let key = id.replace('vis_', '').toUpperCase();
        ui.visible[key] = e.target.checked;
        if(syncActive && typeof saveUILayers === 'function') {
            saveUILayers().catch(err => showToast('Layer visibility could not be saved: ' + err.message));
        }
        drawOverlays();
    });
});
['color_rl','color_ll','color_cw','color_st','color_obj','color_ml','color_mr','color_bev'].forEach(id => {
    document.getElementById(id).addEventListener('change', (e) => {
        let key = id.replace('color_', '').toUpperCase();
        ui.colors[key] = e.target.value;
        if(syncActive && typeof saveUILayers === 'function') {
            saveUILayers().catch(err => showToast('Layer color could not be saved: ' + err.message));
        }
        drawOverlays();
    });
});

/* ---------- Buttons setup ---------- */
document.getElementById('freeze_btn').addEventListener('click', ()=> {
    if(!syncActive) return showToast('Requests are stopped!');
    fetch('/freeze_frame', {method:'POST'})
        .then(async response => {
            const result = await response.json().catch(() => ({}));
            if(!response.ok || !result.success) throw new Error(result.message || 'No camera frame is available yet.');
            isFrozen=true;
            updateFrameModeText();
            updateZoomStatus();
            showToast('Frame frozen');
            noteWorkspaceEvent('info','Camera frame frozen');
        })
        .catch(error => showToast(error.message || 'Could not freeze camera frame'));
});
document.getElementById('unfreeze_btn').addEventListener('click', ()=> {
    if(!syncActive) return showToast('Requests are stopped!');
    fetch('/unfreeze_frame', {method:'POST'})
        .then(async response => {
            const result = await response.json().catch(() => ({}));
            if(!response.ok || !result.success) throw new Error(result.message || 'Could not resume the live frame.');
            isFrozen=false;
            updateFrameModeText();
            updateZoomStatus();
            showToast('Back to live');
            noteWorkspaceEvent('info','Live camera resumed');
        })
        .catch(error => showToast(error.message || 'Could not resume live camera'));
});

document.getElementById('take_picture_btn').addEventListener('click', () => {
    if(!syncActive) return showToast('Requests are stopped!');
    fetch('/take_picture', {method: 'POST'}).then(r => r.json()).then(j => { if (j && j.success) showToast('Picture Taken!'); });
});

document.getElementById('toggle_record_btn').addEventListener('click', () => {
    if(!syncActive) return showToast('Requests are stopped!');
    fetch('/toggle_record', {method: 'POST'}).then(r => r.json()).then(j => {
        if (j && j.success) {
            isRecording = j.recording;
            const statusDiv = document.getElementById('record_status');
            const btn = document.getElementById('toggle_record_btn');
            statusDiv.textContent = 'Recording: ' + (isRecording ? 'Yes' : 'No');
            statusDiv.style.color = isRecording ? '#ef4444' : 'var(--accent)';
            btn.textContent = isRecording ? 'Stop Recording' : 'Start Recording';
            showToast(isRecording ? 'Recording Started' : 'Recording Stopped');
            noteWorkspaceEvent('info',isRecording?'Video recording started':'Video recording stopped');
        }
    });
});

