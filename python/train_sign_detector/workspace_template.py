SIGN_DATASET_WORKSPACE_HTML = r"""
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Traffic Sign Dataset Studio</title>
<style>
:root{
 --bg:#080d17;--panel:#101827;--panel2:#141f31;--panel3:#0b1321;
 --line:rgba(148,163,184,.17);--text:#e8eef8;--muted:#91a1b8;
 --cyan:#41c9e8;--blue:#6ba5ff;--green:#42d392;--amber:#f4bd55;
 --red:#f47787;--radius:15px;--shadow:0 18px 48px rgba(0,0,0,.24)
}
*{box-sizing:border-box}
html{background:var(--bg);scroll-behavior:smooth}
body{margin:0;min-height:100vh;color:var(--text);font:14px/1.45 Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif;background:radial-gradient(ellipse at 12% -4%,rgba(65,201,232,.12),transparent 30%),radial-gradient(ellipse at 90% 0%,rgba(107,165,255,.09),transparent 27%),var(--bg)}
button,input,select,textarea{font:inherit}
button{color:inherit;border:1px solid var(--line);border-radius:9px;background:#172337;min-height:36px;padding:8px 12px;cursor:pointer;transition:border-color .15s,background .15s,transform .15s}
button:hover:not(:disabled){border-color:rgba(65,201,232,.5);background:#1b2b42}
button:active:not(:disabled){transform:translateY(1px)}
button:disabled{opacity:.42;cursor:not-allowed}
button.primary{color:#061722;background:linear-gradient(135deg,#62dcf0,#70baff);border:0;font-weight:750}
button.danger{color:#ffd9df;border-color:rgba(244,119,135,.35);background:rgba(244,119,135,.08)}
input,select,textarea{color:var(--text);background:#0b1423;border:1px solid var(--line);border-radius:9px;padding:9px 10px;width:100%;outline:none}
input:focus,select:focus,textarea:focus{border-color:rgba(65,201,232,.65);box-shadow:0 0 0 3px rgba(65,201,232,.08)}
textarea{resize:vertical;min-height:64px}
label{display:block;color:#aab8ca;font-size:12px;font-weight:650;margin-bottom:6px}
.topbar{height:66px;border-bottom:1px solid var(--line);background:rgba(8,13,23,.82);backdrop-filter:blur(16px);display:flex;align-items:center;justify-content:space-between;padding:0 max(20px,calc((100vw - 1500px)/2));position:sticky;top:0;z-index:20}
.brand{display:flex;align-items:center;gap:12px;min-width:0}
.brand-mark{width:37px;height:37px;border-radius:11px;display:grid;place-items:center;background:linear-gradient(145deg,#2c9db8,#4876d9);font-size:20px;box-shadow:0 8px 22px rgba(65,201,232,.18)}
.brand-title{font-size:14px;font-weight:800;letter-spacing:.02em}
.brand-sub{font-size:11px;color:var(--muted);margin-top:1px}
.top-meta{display:flex;align-items:center;gap:15px;color:var(--muted);font-size:12px}
.dot{width:8px;height:8px;border-radius:50%;display:inline-block;background:#64748b;margin-right:6px}
.dot.ok{background:var(--green);box-shadow:0 0 12px rgba(66,211,146,.4)}
.dot.err{background:var(--red)}
.dot.warn{background:var(--amber)}
.page{width:min(1500px,calc(100% - 32px));margin:22px auto 55px}
.workspace-grid{display:grid;grid-template-columns:minmax(0,1.8fr) minmax(290px,.78fr);gap:16px;align-items:stretch}
.panel{background:linear-gradient(180deg,rgba(18,28,44,.96),rgba(13,22,36,.97));border:1px solid var(--line);border-radius:var(--radius);box-shadow:var(--shadow);overflow:hidden}
.panel-head{padding:16px 18px;border-bottom:1px solid var(--line);display:flex;align-items:center;justify-content:space-between;gap:12px}
.panel-title{font-size:14px;font-weight:800}
.panel-sub{font-size:11px;color:var(--muted);margin-top:3px}
.pill{display:inline-flex;align-items:center;border:1px solid var(--line);border-radius:100px;padding:5px 9px;color:var(--muted);font-size:11px;white-space:nowrap}
.camera-panel{min-width:0}
.camera-stage{padding:14px;background:#070d17}
.frame-shell{position:relative;width:100%;min-height:270px;max-height:690px;border-radius:11px;overflow:hidden;background:repeating-linear-gradient(135deg,#0d1726,#0d1726 12px,#101d2e 12px,#101d2e 24px);display:flex;align-items:center;justify-content:center;border:1px solid rgba(148,163,184,.16)}
#camera_frame{display:block;width:auto;height:auto;max-width:none;max-height:none;object-fit:fill;user-select:none;-webkit-user-drag:none}
#selection_canvas{position:absolute;inset:auto;touch-action:none;cursor:crosshair}
.frame-placeholder{position:absolute;inset:0;display:grid;place-items:center;color:var(--muted);text-align:center;padding:24px;pointer-events:none}
.frame-placeholder strong{display:block;color:#d4deed;margin-bottom:6px;font-size:13px}
.camera-foot{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:11px 16px;border-top:1px solid var(--line);background:#0c1523}
.camera-stats{display:flex;gap:16px;flex-wrap:wrap;color:var(--muted);font-size:11px}
.camera-stats b{color:#dbe5f3;font-weight:700}
.camera-actions{display:flex;gap:8px}
.camera-actions button{min-height:32px;padding:6px 10px;font-size:12px}
.hint{padding:0 17px 13px;color:#8596ad;font-size:11px}
.side-panel{padding:17px;display:flex;flex-direction:column;gap:16px}
.side-title{font-weight:800;font-size:14px}
.step-line{display:flex;align-items:center;gap:8px;color:var(--muted);font-size:11px}
.step-no{width:20px;height:20px;display:grid;place-items:center;border-radius:6px;background:rgba(65,201,232,.12);color:var(--cyan);font-weight:800}
.field{margin-top:12px}
.select-large{font-size:14px;min-height:42px}
.label-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:7px;margin-top:8px}
.label-choice{padding:9px 8px;text-align:left;background:#0c1625;border-color:var(--line);min-height:56px;display:flex;flex-direction:column;justify-content:center;gap:3px}
.label-choice strong{font-size:12px}
.label-choice span{font-size:10px;color:var(--muted)}
.label-choice.active{border-color:rgba(65,201,232,.78);background:rgba(65,201,232,.1);box-shadow:inset 0 0 0 1px rgba(65,201,232,.22)}
.label-choice.active span{color:#9fe8f4}
.two-fields{display:grid;grid-template-columns:1fr 1fr;gap:9px}
.range-line{display:flex;justify-content:space-between;align-items:center;color:var(--muted);font-size:11px;margin-bottom:4px}
input[type=range]{padding:0;border:0;box-shadow:none;background:transparent;accent-color:var(--cyan)}
.save-button{width:100%;min-height:45px;font-size:13px;letter-spacing:.01em}
.selection-info{border:1px dashed rgba(65,201,232,.28);background:rgba(65,201,232,.05);border-radius:9px;padding:10px;color:#9eb0c7;font-size:11px;min-width:0}
.selection-info b{color:#dbe8f6}
.selection-actions{display:grid;grid-template-columns:minmax(0,1fr) 44px;gap:8px;align-items:stretch}
.cancel-crop-button{display:none;align-items:center;justify-content:center;min-height:45px;padding:0;font-size:25px;line-height:1;color:#ffd9df;border-color:rgba(244,119,135,.4);background:rgba(244,119,135,.1)}
.cancel-crop-button.visible{display:flex}
.cancel-crop-button:hover:not(:disabled){background:rgba(244,119,135,.2);border-color:rgba(244,119,135,.7)}
.model-toolbar{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.model-toolbar button{min-height:34px;padding:7px 11px;font-size:11px;font-weight:750}
.model-toolbar #train_model{min-width:112px}
.model-toolbar #test_mode{min-width:124px}
.model-status{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:10px 16px;border-bottom:1px solid var(--line);background:rgba(7,13,23,.35)}
.model-status-main{display:flex;align-items:center;gap:9px;min-width:0;flex:1}
.model-status-copy{min-width:0}
.model-status-copy strong{display:block;color:#dce7f5;font-size:11px}
.model-status-copy small{display:block;color:var(--muted);font-size:10px;overflow-wrap:anywhere}
.model-metrics{display:flex;align-items:center;gap:12px;flex-wrap:wrap;color:var(--muted);font-size:10px}
.model-metrics b{color:#d8e6f4;font-variant-numeric:tabular-nums}
.model-status.testing{border-bottom-color:rgba(65,201,232,.28);background:rgba(65,201,232,.06)}
.training-augmentation{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:9px 16px;border-bottom:1px solid var(--line);background:rgba(65,163,232,.035)}
.training-augmentation label{display:flex;align-items:center;gap:8px;margin:0;color:#d8e9f5;font-size:11px;font-weight:700;cursor:pointer}
.training-augmentation input{width:15px;height:15px;margin:0;accent-color:var(--cyan)}
.training-augmentation small{color:var(--muted);font-size:10px;line-height:1.4}
.training-augmentation:has(input:disabled){opacity:.6}
#selection_canvas.test-mode{pointer-events:none;cursor:default}
.dataset-home{display:inline-flex;align-items:center;gap:6px;min-height:30px;padding:5px 9px;font-size:10px;color:#b9eefa;border-color:rgba(65,201,232,.3);background:rgba(65,201,232,.07);white-space:nowrap}
.gallery-path-actions{display:flex;align-items:center;gap:8px}
.toast-host{position:fixed;right:18px;bottom:18px;z-index:1000;width:min(360px,calc(100vw - 32px));display:grid;gap:8px;pointer-events:none}
.toast{margin:0;padding:10px 12px;border:1px solid var(--line);border-radius:11px;font-size:12px;line-height:1.4;overflow-wrap:anywhere;box-shadow:0 12px 34px rgba(0,0,0,.38);backdrop-filter:blur(16px);opacity:0;visibility:hidden;transform:translateY(8px);transition:opacity .16s ease,transform .16s ease,visibility .16s}
.toast.show{opacity:1;visibility:visible;transform:translateY(0)}
.toast.error{color:#ffdce1;border-color:rgba(244,119,135,.42);background:rgba(48,22,34,.94)}
.toast.success{color:#c8f7df;border-color:rgba(66,211,146,.38);background:rgba(14,42,37,.94)}
.toast.info{color:#c4edfa;border-color:rgba(65,201,232,.34);background:rgba(13,34,49,.94)}
@media(prefers-reduced-motion:reduce){.toast{transition:none}}
.gallery-panel{margin-top:18px}
.dataset-management{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:10px 16px;border-bottom:1px solid var(--line);background:rgba(7,13,23,.2)}
.dataset-numbering{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.dataset-numbering label{margin:0;white-space:nowrap}
.dataset-numbering input{width:126px;min-height:33px;padding:6px 9px;font-size:12px;font-variant-numeric:tabular-nums}
.dataset-numbering button,.dataset-management-actions button{min-height:33px;padding:6px 10px;font-size:11px}
.dataset-numbering small{color:var(--muted);font-size:10px}
.dataset-management-actions{display:flex;align-items:center;gap:7px;flex-wrap:wrap}
@media(max-width:620px){.dataset-numbering{width:100%}.dataset-numbering small{flex-basis:100%}.dataset-management-actions{width:100%}.dataset-management-actions button{flex:1}}
.gallery-head{display:flex;align-items:center;justify-content:space-between;gap:14px;padding:17px 18px;border-bottom:1px solid var(--line)}
.gallery-heading{display:flex;align-items:center;gap:10px}
.gallery-heading .folder-glyph{font-size:20px}
.gallery-heading strong{font-size:14px}
.gallery-heading small{display:block;color:var(--muted);font-size:11px;margin-top:2px}
.gallery-toolbar{display:flex;align-items:center;gap:7px;flex-wrap:wrap}
.gallery-toolbar input{width:min(230px,38vw);min-height:35px;font-size:12px}
.view-btn{min-height:34px;padding:6px 10px;font-size:11px;color:var(--muted)}
.view-btn.active{color:#bff4fb;border-color:rgba(65,201,232,.55);background:rgba(65,201,232,.09)}
.gallery-layout{display:grid;grid-template-columns:215px minmax(0,1fr);min-height:370px}
.folder-rail{padding:13px 10px;border-right:1px solid var(--line);background:rgba(7,13,23,.26)}
.rail-caption{padding:5px 9px 9px;color:#64758d;text-transform:uppercase;letter-spacing:.11em;font-size:9px;font-weight:800}
.folder-row{display:flex;align-items:center;gap:9px;width:100%;min-height:38px;text-align:left;padding:7px 9px;background:transparent;border-color:transparent;color:#aebbd0;font-size:11px}
.folder-row.active{background:rgba(65,201,232,.09);border-color:rgba(65,201,232,.2);color:#e2faff}
.folder-icon{font-size:15px;width:20px;text-align:center}
.folder-name{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.folder-count{font-variant-numeric:tabular-nums;color:#73859e;font-size:10px}
.gallery-main{padding:15px 16px;min-width:0}
.gallery-path{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:13px;color:var(--muted);font-size:11px}
.gallery-path b{color:#dbe6f5}
.gallery-content{min-height:245px}
.file-selection-bar{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin:0 0 12px;padding:9px 11px;border:1px solid var(--line);border-radius:9px;background:rgba(7,13,23,.32)}
.file-selection-status{font-size:11px;color:var(--muted)}
.file-selection-status strong{color:#e1edf9;font-variant-numeric:tabular-nums}
.file-selection-actions{display:flex;align-items:center;gap:7px;flex-wrap:wrap}
.file-selection-actions button{min-height:30px;padding:5px 9px;font-size:10px}
.file-selection-actions button:disabled{opacity:.42;cursor:not-allowed}
.bulk-delete-card{width:min(720px,100%);max-height:88vh;overflow:hidden;background:#101a2a;border:1px solid var(--line);border-radius:15px;box-shadow:0 25px 80px rgba(0,0,0,.55);display:flex;flex-direction:column}
.delete-review-intro{padding:12px 16px;color:var(--muted);font-size:11px;border-bottom:1px solid var(--line)}
.delete-review-intro strong{display:block;color:#f2d6d9;font-size:13px;margin-bottom:4px}
.delete-review-list{padding:8px 14px;overflow:auto;min-height:90px}
.delete-review-row{display:grid;grid-template-columns:52px minmax(0,1fr) auto;align-items:center;gap:11px;padding:8px 2px;border-bottom:1px solid rgba(148,163,184,.12)}
.delete-review-row:last-child{border-bottom:0}
.delete-review-row img{width:52px;height:44px;object-fit:contain;background:#080f1c;border-radius:6px}
.delete-review-copy{min-width:0}
.delete-review-copy strong{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#e3edf8;font-size:11px}
.delete-review-copy small{display:block;color:var(--muted);font-size:10px;margin-top:3px}
.queue-remove{min-height:28px;padding:4px 8px;color:#ffd9df;border-color:rgba(244,119,135,.3);font-size:10px}
.bulk-delete-card .modal-actions{border-top:1px solid var(--line);padding-top:12px}
.bulk-move-card{width:min(760px,100%)}
.move-review-intro>div{color:#9eafc5;font-size:10px;line-height:1.45;margin-top:5px}
.move-destination{display:grid;grid-template-columns:125px minmax(0,1fr);align-items:center;gap:10px;margin-top:12px;color:#dce7f5;font-size:11px;font-weight:700}
.move-destination select{min-height:34px;padding:6px 9px;font-size:11px}
.move-target-hint{color:#86dceb!important;font-size:10px!important;margin-top:7px!important}
@media(max-width:520px){.file-selection-bar{align-items:flex-start}.file-selection-actions{width:100%}.file-selection-actions button{flex:1}.delete-review-row{grid-template-columns:44px minmax(0,1fr) auto}.delete-review-row img{width:44px;height:40px}}
.folder-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:12px}
.folder-card{padding:0;overflow:hidden;text-align:left;background:#0b1422;border-radius:11px}
.folder-preview{height:104px;background:#101d2e;display:grid;place-items:center;overflow:hidden}
.folder-preview img{width:100%;height:100%;object-fit:contain;padding:7px}
.folder-preview .empty-folder{font-size:34px;opacity:.65}
.folder-card-info{padding:10px 11px;display:flex;justify-content:space-between;gap:8px;align-items:center}
.folder-card-info strong{font-size:11px}.folder-card-info small{color:var(--muted);font-size:10px}
.sample-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(148px,1fr));gap:11px}
.sample-card{background:#0b1422;border:1px solid var(--line);border-radius:10px;overflow:hidden;cursor:pointer;transition:border-color .14s,transform .14s}
.sample-card.selected{border-color:rgba(65,201,232,.88);box-shadow:0 0 0 1px rgba(65,201,232,.28)}
.sample-select{position:absolute;top:8px;left:8px;z-index:2;width:19px;height:19px;margin:0;accent-color:#42cbe4;cursor:pointer;filter:drop-shadow(0 1px 3px rgba(0,0,0,.7))}
.sample-list-select{width:17px;height:17px;margin:0 7px 0 0;vertical-align:middle;accent-color:#42cbe4;cursor:pointer}
.sample-details .select-cell{width:38px;text-align:center}
.sample-details .select-cell input{width:16px;height:16px;accent-color:#42cbe4;cursor:pointer}
.sample-card:hover{border-color:rgba(65,201,232,.5);transform:translateY(-2px)}
.sample-thumb{position:relative;height:132px;background:#101b2b;display:grid;place-items:center;overflow:hidden}
.sample-thumb img{width:100%;height:100%;object-fit:contain;padding:5px}
.sample-info{padding:8px 9px;min-width:0}
.sample-name{font-size:11px;font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.sample-meta{font-size:10px;color:var(--muted);margin-top:3px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.sample-list{border:1px solid var(--line);border-radius:9px;overflow:hidden}
.sample-list-row{display:grid;grid-template-columns:minmax(150px,1.5fr) repeat(3,minmax(95px,1fr));gap:12px;align-items:center;padding:9px 11px;border-bottom:1px solid var(--line);font-size:11px;cursor:pointer}
.sample-list-row:last-child{border-bottom:0}
.sample-list-row:hover{background:rgba(65,201,232,.05)}
.sample-list-row.header{background:#0a1321;color:#8294ad;font-size:10px;font-weight:800;cursor:default}
.sample-list-row .muted{color:var(--muted)}
.sample-list-row.compact{grid-template-columns:minmax(0,1fr) 120px}
.sample-details{border:1px solid var(--line);border-radius:9px;overflow:auto}
.sample-details table{width:100%;border-collapse:collapse;min-width:650px;font-size:11px}
.sample-details th,.sample-details td{padding:10px 11px;text-align:left;border-bottom:1px solid var(--line);white-space:nowrap}
.sample-details th{color:#8294ad;background:#0a1321;font-size:10px;position:sticky;top:0}
.sample-details tr:not(:last-child) td{border-bottom:1px solid var(--line)}
.sample-details tbody tr{cursor:pointer}.sample-details tbody tr:hover{background:rgba(65,201,232,.05)}
.pagination{display:flex;align-items:center;justify-content:space-between;gap:10px;padding-top:13px;color:var(--muted);font-size:10px}
.pagination-controls{display:flex;gap:6px}.pagination-controls button{min-height:29px;padding:4px 9px;font-size:10px}
.empty-state{border:1px dashed var(--line);border-radius:11px;padding:34px 15px;text-align:center;color:var(--muted);font-size:12px}
.empty-state strong{display:block;color:#d3ddeb;margin-bottom:5px}
.modal{display:none;position:fixed;inset:0;background:rgba(1,5,12,.82);backdrop-filter:blur(7px);z-index:50;padding:20px;align-items:center;justify-content:center}
.modal.show{display:flex}
.modal-card{width:min(900px,100%);max-height:92vh;overflow:auto;background:#101a2a;border:1px solid var(--line);border-radius:15px;box-shadow:0 25px 80px rgba(0,0,0,.55)}
.modal-head{display:flex;justify-content:space-between;align-items:center;padding:13px 16px;border-bottom:1px solid var(--line)}
.modal-title{font-size:12px;font-weight:800;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.modal-body{display:grid;grid-template-columns:minmax(0,1.3fr) minmax(230px,.7fr);gap:16px;padding:15px}
.modal-image-wrap{background:#070d17;border-radius:10px;min-height:250px;display:grid;place-items:center}
.modal-image-wrap img{max-width:100%;max-height:65vh;object-fit:contain}
.modal-meta{display:grid;grid-template-columns:1fr 1fr;gap:10px;align-content:start}
.meta-cell{background:#0a1321;border:1px solid var(--line);border-radius:8px;padding:9px}
.meta-cell small{display:block;color:var(--muted);font-size:9px;margin-bottom:4px}.meta-cell strong{font-size:11px;overflow-wrap:anywhere}
.modal-note{grid-column:1/-1}
.modal-actions{display:flex;justify-content:flex-end;gap:8px;padding:0 15px 15px}
.footer-note{color:#697c95;font-size:10px;text-align:center;margin:14px 0}
@media(max-width:980px){.workspace-grid{grid-template-columns:1fr}.side-panel{display:grid;grid-template-columns:1fr 1fr;align-items:start}.side-panel .side-title,.side-panel .step-line,.side-panel .save-button,.side-panel .selection-info{grid-column:1/-1}}
@media(max-width:700px){.model-status{align-items:flex-start}.model-toolbar{width:100%}.model-toolbar button{flex:1}.gallery-path{align-items:flex-start}.topbar{padding:0 12px}.top-meta .top-extra{display:none}.page{width:calc(100% - 20px);margin-top:12px}.side-panel{display:flex}.gallery-head{align-items:flex-start;flex-direction:column}.gallery-layout{grid-template-columns:1fr}.folder-rail{border-right:0;border-bottom:1px solid var(--line);display:flex;overflow:auto;gap:5px;padding:8px}.rail-caption{display:none}.folder-row{width:auto;flex:0 0 auto}.folder-row .folder-count{display:none}.gallery-main{padding:12px}.gallery-toolbar{width:100%}.gallery-toolbar input{flex:1;width:auto}.modal-body{grid-template-columns:1fr}.modal-meta{grid-template-columns:1fr 1fr}.sample-list-row{grid-template-columns:minmax(130px,1fr) 90px}.sample-list-row .wide-col{display:none}}
/* Compact first-screen capture workspace */
.page{margin:12px auto 42px}
.workspace-grid{grid-template-columns:minmax(0,1.7fr) minmax(320px,.82fr);gap:12px;align-items:stretch}
.panel-head{padding:10px 14px;min-height:46px}
.panel-title{font-size:13px}
.panel-sub{font-size:10px;margin-top:1px}
.camera-panel{display:flex;flex-direction:column;min-width:0}
.model-status{padding:7px 12px;gap:9px;min-height:43px;flex-wrap:nowrap}
.model-status-main{flex:1 1 0}
.model-status-copy strong{font-size:10px}
.model-status-copy small{font-size:9px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:440px}
.model-metrics{gap:9px;white-space:nowrap;font-size:9px}
.camera-panel>.panel-head[style]{min-height:38px;padding:6px 13px!important}
.camera-panel>.panel-head[style] .panel-sub{display:none}
.camera-stage{padding:8px}
.frame-shell{height:clamp(220px,43vh,440px);min-height:0;max-height:none;border-radius:9px}
.camera-foot{padding:8px 10px;gap:8px;align-items:center}
.camera-stats{gap:10px;font-size:9px;white-space:nowrap}
.camera-actions{display:flex;align-items:center;justify-content:flex-end;gap:5px;flex-wrap:nowrap;min-width:0}
.camera-actions button{min-height:29px;padding:5px 8px;font-size:10px;white-space:nowrap}
.camera-actions #train_model{min-width:78px}
.camera-actions #test_mode{min-width:106px}
.camera-actions #clear_selection{min-width:86px}
.camera-actions #refresh_gallery{min-width:62px}
.hint{padding:0 12px 8px;font-size:9px;line-height:1.3}
.side-panel{padding:11px 12px;gap:9px;display:flex;flex-direction:column;justify-content:flex-start}
.side-title{display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:12px;min-height:20px}
.side-shortcuts{font-size:9px;color:var(--muted);font-weight:500;white-space:nowrap}
.compact-field{min-width:0}
.side-panel label{font-size:10px;margin-bottom:4px}
.label-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:5px;margin-top:5px}
.label-choice{min-height:42px;padding:5px 8px;gap:1px;border-radius:7px}
.label-choice strong{font-size:10px}
.label-choice span{font-size:9px}
.two-fields{gap:8px}
.context-fields{margin-top:0}
.context-fields select{min-height:33px;padding:5px 8px;font-size:10px}
.secondary-fields{align-items:end}
.padding-field{min-width:0}
.padding-field .range-line{margin-bottom:0;font-size:9px}
.padding-field input[type=range]{height:20px}
.note-field{min-width:0}
.note-field textarea{min-height:38px;height:38px;padding:6px 8px;font-size:10px;line-height:1.3;resize:none}
.selection-info{padding:7px 9px;font-size:10px;line-height:1.3;border-radius:7px}
.selection-actions{grid-template-columns:minmax(0,1fr) 38px;gap:6px}
.save-button{min-height:36px;font-size:11px}
.cancel-crop-button{min-height:36px;font-size:20px}
.gallery-panel{margin-top:14px}
@media(max-height:780px) and (min-width:981px){
 .page{margin-top:8px}
 .frame-shell{height:clamp(190px,39vh,330px)}
 .side-panel{padding:9px 11px;gap:7px}
 .label-choice{min-height:38px}
 .note-field textarea{min-height:34px;height:34px}
 .camera-foot{padding-top:6px;padding-bottom:6px}
 .hint{padding-bottom:6px}
}
@media(max-width:1180px) and (min-width:981px){
 .workspace-grid{grid-template-columns:minmax(0,1.45fr) minmax(300px,.9fr)}
 .camera-actions button{padding-left:6px;padding-right:6px;font-size:9px}
 .camera-actions #test_mode{min-width:94px}
 .camera-actions #clear_selection{min-width:78px}
 .camera-stats{gap:7px;font-size:8px}
}
@media(max-width:980px){
 .workspace-grid{grid-template-columns:1fr}
 .frame-shell{height:clamp(240px,48vh,420px)}
 .side-panel{display:grid;grid-template-columns:1fr 1fr;align-items:start}
 .side-panel .side-title,.side-panel .compact-field,.side-panel .context-fields,.side-panel .note-field,.side-panel .selection-info,.side-panel .selection-actions{grid-column:1/-1}
 .side-shortcuts{font-size:9px}
}
@media(max-width:700px){
 .camera-foot{align-items:flex-start;flex-direction:column}
 .camera-actions{width:100%;justify-content:space-between;flex-wrap:wrap}
 .camera-actions button{flex:1}
 .model-status{align-items:flex-start;flex-wrap:wrap}
 .model-status-main{flex-basis:100%}
 .model-metrics{width:100%}
 .side-panel{display:flex}
 .frame-shell{height:clamp(220px,42vh,360px)}
 .side-title{align-items:flex-start;flex-direction:column}
}
/* Let the capture workspace use the remaining first-screen height.
   The gallery intentionally stays below the fold. */
@media(min-width:981px){
 .workspace-grid{
  height:calc(100vh - 98px);
  height:calc(100svh - 98px);
  min-height:0;
 }
 .camera-panel{min-height:0}
 .camera-stage{
  flex:1 1 auto;
  min-height:0;
  display:flex;
 }
 .frame-shell{
  flex:1 1 auto;
  width:100%;
  height:auto;
  min-height:0;
  max-height:none;
 }
 .side-panel{min-height:0}
}
@media(max-width:980px){
 .workspace-grid{height:auto;min-height:0}
 .camera-stage{flex:0 0 auto;display:block}
 .frame-shell{flex:none}
}
.test-debug-preferences{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:7px 12px;border-bottom:1px solid var(--line);background:rgba(7,15,28,.48);min-width:0}
.test-debug-preferences .test-debug-toggle{color:#c6d4e5;font-size:10px;flex:0 0 auto}
.test-debug-preferences small{color:var(--muted);font-size:9px;text-align:right}
.test-diagnostics{flex:0 0 auto;padding:7px 12px;background:rgba(7,15,28,.76);border-bottom:1px solid var(--line);min-width:0}
.test-diagnostics[hidden]{display:none!important}
.test-diagnostics-head{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:5px;font-size:10px}
.test-diagnostics-head strong{font-size:10px;color:var(--text)}
.test-diagnostics-head small{font-size:9px;color:var(--muted);text-align:right}
.test-debug-toggle{display:flex;align-items:center;gap:5px;color:var(--muted);font-size:9px;white-space:nowrap;cursor:pointer}
.test-debug-toggle input{width:12px;height:12px;margin:0;accent-color:var(--accent)}
.test-debug-toggle input:disabled{opacity:.55}
.test-candidate-list{display:flex;flex-direction:column;gap:4px;max-height:112px;overflow:auto;overscroll-behavior:contain}
.test-candidate-row{display:grid;grid-template-columns:46px minmax(0,1fr) auto;align-items:center;gap:8px;padding:5px 7px;border:1px solid var(--line);border-radius:7px;background:rgba(148,163,184,.045);font-size:9px}
.test-candidate-row.accepted{border-left:2px solid var(--green)}
.test-candidate-row.rejected{border-left:2px solid var(--amber)}
.test-candidate-row.suppressed{border-left:2px solid #94a3b8}
.test-candidate-thumb{width:44px;height:40px;object-fit:contain;background:rgba(0,0,0,.24);border-radius:5px;border:1px solid var(--line)}
.test-candidate-main{min-width:0;display:grid;gap:2px}
.test-candidate-main strong{font-size:9px;color:var(--text);overflow-wrap:anywhere}
.test-candidate-main small{font-size:8px;color:var(--muted);overflow-wrap:anywhere}
.test-candidate-action{padding:4px 7px;min-height:25px;font-size:8px;white-space:nowrap}
.test-candidate-action:disabled{opacity:.55;cursor:default}
.test-candidate-empty{padding:7px;color:var(--muted);font-size:9px}
@media(max-width:700px){
 .test-debug-preferences{align-items:flex-start;flex-direction:column;gap:3px}
 .test-debug-preferences small{text-align:left}
 .test-diagnostics-head{align-items:flex-start;flex-direction:column;gap:2px}
 .test-diagnostics-head small{text-align:left}
 .test-candidate-row{grid-template-columns:42px minmax(0,1fr) auto}
}
</style>
</head>
<body>
<header class="topbar">
 <div class="brand">
  <div class="brand-mark">◫</div>
  <div><div class="brand-title">TRAFFIC SIGN DATASET STUDIO</div><div class="brand-sub">Live crop · Label · Organize · Train</div></div>
 </div>
 <div class="top-meta"><span><i id="camera_dot" class="dot warn"></i><span id="camera_state">Connecting camera</span></span><span class="top-extra" id="resolution_meta">—</span><span class="pill" id="total_count">0 samples</span></div>
</header>
<main class="page">

 <section class="workspace-grid">
  <article class="panel camera-panel">
   <div class="panel-head">
    <div><div class="panel-title">Live camera & sign recognition</div><div class="panel-sub">Drag around a sign to capture a labelled crop</div></div>
   </div>
   <div class="model-status">
    <div class="model-status-main">
     <i id="model_dot" class="dot warn"></i>
     <div class="model-status-copy"><strong id="model_state">Model not trained in this session</strong><small id="model_message">Collect samples from at least two classes, then train.</small></div>
    </div>
    <div class="model-metrics">
     <span id="model_accuracy">Accuracy <b>—</b></span>
     <span id="model_sample_count">Samples <b>0</b></span>
     <span id="test_summary">Test <b>off</b></span>
    </div>
   </div>
   <div class="training-augmentation">
    <label for="directional_rotation_augmentation">
     <input id="directional_rotation_augmentation" type="checkbox">
     Directional rotation augmentation
    </label>
    <small>STRAIGHT → RIGHT (90° CW) / LEFT (90° CCW) · LEFT ↔ RIGHT (180°). Synthetic samples are used only during training.</small>
   </div>
   <div class="test-debug-preferences">
    <label class="test-debug-toggle" for="test_hide_reject_error">
     <input id="test_hide_reject_error" type="checkbox"> Hide REJECT / ERROR overlays
    </label>
    <small>Hides rejected candidate boxes and diagnostic rows; it does not change SVM decisions or robot control.</small>
   </div>
   <div id="test_diagnostics" class="test-diagnostics" hidden>
    <div class="test-diagnostics-head">
     <strong>Candidate diagnostics</strong>
     <small id="test_diagnostics_summary">Waiting for analysed candidates</small>
    </div>
    <div id="test_candidate_list" class="test-candidate-list">
     <div class="test-candidate-empty">Start Test Mode to inspect colour proposals, predictions and rejected crops.</div>
    </div>
   </div>
   <div class="panel-head" style="padding-top:10px;padding-bottom:10px">
    <div><div class="panel-title">Frame workspace</div><div class="panel-sub">Drag a rectangle around exactly one traffic sign · Test Mode overlays detections</div></div>
    <span class="pill" id="frame_meta">Waiting for frame</span>
   </div>
   <div class="camera-stage">
    <div class="frame-shell" id="frame_shell">
     <img id="camera_frame" alt="Live camera frame">
     <canvas id="selection_canvas"></canvas>
     <div class="frame-placeholder" id="frame_placeholder"><div><strong>Waiting for camera</strong>Make sure the camera is connected and producing frames.</div></div>
    </div>
   </div>
   <div class="camera-foot">
    <div class="camera-stats"><span>Resolution <b id="frame_dimensions">—</b></span><span>Frame <b id="frame_sequence">—</b></span><span>FPS <b id="camera_fps">—</b></span></div>
    <div class="camera-actions">
     <button id="train_model" class="primary" type="button">Train SVM</button>
     <button id="test_mode" type="button" disabled>Start Test Mode</button>
     <button id="clear_selection" type="button">Clear selection</button>
     <button id="refresh_gallery" type="button" title="Refresh dataset gallery">Gallery ↻</button>
    </div>
   </div>
   <div class="hint">Tip: include the complete sign border, but avoid large areas of the background. The crop is saved in its original color.</div>
  </article>
  <aside class="panel side-panel">
   <div class="side-title"><span>Create labelled sample</span><span class="side-shortcuts">0–5 class · Enter save · Esc clear</span></div>
   <div class="compact-field">
    <label>Traffic-sign class</label>
    <div class="label-grid" id="label_grid">
     <button class="label-choice" data-label="0"><strong>0 · ERROR</strong><span>Hard negative</span></button>
     <button class="label-choice active" data-label="1"><strong>1 · STOP</strong><span>Stop sign</span></button>
     <button class="label-choice" data-label="2"><strong>2 · TURN RIGHT</strong><span>Right direction</span></button>
     <button class="label-choice" data-label="3"><strong>3 · TURN LEFT</strong><span>Left direction</span></button>
     <button class="label-choice" data-label="4"><strong>4 · STRAIGHT</strong><span>Go straight</span></button>
     <button class="label-choice" data-label="5"><strong>5 · PARK</strong><span>Parking sign</span></button>
    </div>
   </div>
   <div class="two-fields context-fields">
    <div><label for="technique">Capture technique</label><select id="technique" class="select-large"><option value="natural">Natural capture</option><option value="hard_negative">Hard negative</option><option value="far_range">Far range</option><option value="motion_blur">Motion blur</option><option value="partial_occlusion">Partial occlusion</option><option value="oblique_view">Oblique view</option></select></div>
    <div><label for="lighting">Lighting</label><select id="lighting" class="select-large"><option value="unknown">Not specified</option><option value="daylight">Daylight</option><option value="shadow">Shadow</option><option value="overcast">Overcast</option><option value="low_light">Low light</option><option value="artificial">Artificial light</option><option value="backlight">Backlight</option></select></div>
   </div>
   <div class="two-fields context-fields secondary-fields">
    <div><label for="view_angle">View angle</label><select id="view_angle"><option value="unknown">Not specified</option><option value="front">Front</option><option value="oblique">Oblique</option><option value="tilted">Tilted</option></select></div>
    <div class="padding-field">
     <div class="range-line"><label for="padding">Crop padding</label><span id="padding_value">5%</span></div>
     <input id="padding" type="range" min="0" max="25" step="1" value="5">
    </div>
   </div>
   <div class="note-field"><label for="note">Note (optional)</label><textarea id="note" maxlength="240" placeholder="e.g. deep shadow, far away, partly covered..."></textarea></div>
   <div class="selection-info" id="selection_info">No selection yet. Drag on the frame to create a crop.</div>
   <div class="selection-actions">
    <button id="save_sample" class="primary save-button" disabled>Save crop <span>↗</span></button>
    <button id="cancel_crop" class="cancel-crop-button" type="button" aria-label="Cancel crop and return to live stream" title="Cancel crop and return to live stream">×</button>
   </div>
  </aside>
 </section>

 <section class="panel gallery-panel">
  <div class="gallery-head">
   <div class="gallery-heading"><span class="folder-glyph">▤</span><div><strong>Dataset file explorer</strong><small>Browse class folders, previews and sample metadata</small></div></div>
   <div class="gallery-toolbar">
    <input id="gallery_search" type="search" maxlength="120" placeholder="Search filenames or notes…">
    <button class="view-btn active" data-view="folders" title="Folder previews">Folders</button>
    <button class="view-btn" data-view="large" title="Large thumbnails">Large</button>
    <button class="view-btn" data-view="details" title="Detailed table">Details</button>
    <button class="view-btn" data-view="list" title="Filename list">List</button>
   </div>
  </div>
  <div class="dataset-management">
   <div class="dataset-numbering">
    <label for="start_index">Start numbering at</label>
    <input id="start_index" type="number" min="0" max="9999999999" step="1" value="1" inputmode="numeric">
    <button id="apply_start_index" type="button">Apply</button>
    <small id="start_index_hint">Apply renumbers existing images from this number; new captures continue afterward.</small>
   </div>
   <div class="dataset-management-actions">
    <button id="download_dataset_zip" type="button" title="Download all class folders as a ZIP archive">Download dataset ZIP</button>
    <button id="delete_all_samples" class="danger" type="button" title="Permanently delete all collected images">Delete all samples</button>
   </div>
  </div>
  <div class="gallery-layout">
   <aside class="folder-rail">
    <div class="rail-caption">Dataset folders</div>
    <button class="folder-row active" data-folder="all"><span class="folder-icon">▦</span><span class="folder-name">All samples</span><span class="folder-count" id="all_count">0</span></button>
    <div id="folder_rows"></div>
   </aside>
   <div class="gallery-main">
    <div class="gallery-path">
     <span id="gallery_path"><b>Dataset</b> / Folders</span>
     <div class="gallery-path-actions">
      <span id="gallery_summary">0 items</span>
      <button id="gallery_home" class="dataset-home" type="button" title="Return to dataset root">⌂ Dataset Home</button>
     </div>
    </div>
    <div class="file-selection-bar" id="file_selection_bar">
     <span class="file-selection-status" id="selection_status"><strong>0</strong> selected</span>
     <div class="file-selection-actions">
      <button id="select_all_filtered" type="button">Select all matching</button>
      <button id="clear_file_selection" type="button" disabled>Clear selection</button>
      <button id="review_bulk_move" type="button" disabled>Review move list</button>
      <button id="review_bulk_delete" class="danger" type="button" disabled>Review delete list</button>
     </div>
    </div>
    <div id="gallery_content" class="gallery-content"><div class="empty-state"><strong>Loading dataset…</strong>Reading sample folders.</div></div>
    <div class="pagination"><span id="page_label">—</span><span class="pagination-controls"><button id="page_prev" disabled>Previous</button><button id="page_next" disabled>Next</button></span></div>
   </div>
  </div>
 </section>
 <div class="footer-note">Samples are saved as colour crops under collected_dataset/&lt;class_id&gt;/ and can be passed directly to the training pipeline.</div>
</main>

<div class="toast-host" aria-live="polite" aria-atomic="true">
 <div id="banner" class="toast" role="status"></div>
</div>

<div class="modal" id="sample_modal">
 <div class="modal-card">
  <div class="modal-head"><div class="modal-title" id="modal_title">Sample</div><button id="modal_close">Close ✕</button></div>
  <div class="modal-body">
   <div class="modal-image-wrap"><img id="modal_image" alt="Selected traffic sign crop"></div>
   <div class="modal-meta" id="modal_meta"></div>
  </div>
  <div class="modal-actions"><button id="modal_delete" class="danger">Delete sample</button></div>
 </div>
</div>

<div class="modal" id="delete_review_modal">
 <div class="bulk-delete-card">
  <div class="modal-head">
   <div class="modal-title">Review files before deletion</div>
   <button id="delete_review_close" type="button">Close ✕</button>
  </div>
  <div class="delete-review-intro">
   <strong><span id="delete_review_count">0</span> files will be permanently deleted</strong>
   Check the thumbnails, class folders and filenames below. Remove anything from this queue before confirming.
  </div>
  <div class="delete-review-list" id="delete_review_list"></div>
  <div class="modal-actions">
   <button id="cancel_bulk_delete" type="button">Cancel</button>
   <button id="confirm_bulk_delete" class="danger" type="button" disabled>Delete selected files</button>
  </div>
 </div>
</div>

<div class="modal" id="move_review_modal">
 <div class="bulk-delete-card bulk-move-card">
  <div class="modal-head">
   <div class="modal-title">Review files before moving</div>
   <button id="move_review_close" type="button">Close ✕</button>
  </div>
  <div class="delete-review-intro move-review-intro">
   <strong><span id="move_review_count">0</span> selected files will be moved and relabelled</strong>
   <div>Image pixels stay unchanged. The destination folder, filename and label metadata are updated together.</div>
   <label class="move-destination" for="move_target_class">Destination class
    <select id="move_target_class">
     <option value="0">0 · ERROR / hard negative</option>
     <option value="1">1 · STOP</option>
     <option value="2">2 · TURN RIGHT</option>
     <option value="3">3 · TURN LEFT</option>
     <option value="4">4 · STRAIGHT</option>
     <option value="5">5 · PARK</option>
    </select>
   </label>
   <div class="move-target-hint" id="move_target_hint">Choose the class that should become the new training label.</div>
  </div>
  <div class="delete-review-list" id="move_review_list"></div>
  <div class="modal-actions">
   <button id="cancel_bulk_move" type="button">Cancel</button>
   <button id="confirm_bulk_move" class="primary" type="button" disabled>Move selected files</button>
  </div>
 </div>
</div>

<script>
const $ = (id) => document.getElementById(id);
let frameSequence = null, frameWidth = 0, frameHeight = 0, frameBusy = false, frameTimer = null;
let frameObjectUrl = null, drawing = false, dragStart = null, selection = null, selectionSequence = null;
let framePollIntervalMs = 125, gallerySearchTimer = null, galleryRequestId = 0;
let selectedLabel = 1, activeView = "folders", activeFolder = null, samples = [], folders = [];
let pageIndex = 0, pageSize = 48, sampleTotal = 0, selectedSample = null, galleryLoading = false;
let selectedSamples = new Map(), selectionAnchorKey = null, selectedAllMatchingKey = null;
let bulkDeleteBusy = false, bulkMoveBusy = false, datasetManagementBusy = false;
let testMode = false, trainingPollTimer = null, modelStatusBusy = false;

function banner(message, kind="info"){
 const el=$("banner");
 el.textContent=message||"Unknown error";
 el.className="toast show "+kind;
 clearTimeout(banner.timer);
 banner.timer=setTimeout(()=>{el.className="toast";},3200);
}
function htmlEscape(value){
 return String(value??"").replace(/[&<>"']/g,char=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[char]));
}
function renderTestCandidateDiagnostics(test){
 const panel=$("test_diagnostics");
 const list=$("test_candidate_list");
 const hideRejected=!!test.hide_reject_error;
 const toggle=$("test_hide_reject_error");
 if(toggle)toggle.checked=hideRejected;
 panel.hidden=!testMode;
 if(!testMode){list.replaceChildren();return;}
 const candidates=Array.isArray(test.candidate_diagnostics)?test.candidate_diagnostics:[];
 const visibleCandidates=hideRejected?candidates.filter(candidate=>!!candidate.accepted):candidates;
 const total=Number(test.candidate_count||candidates.length);
 const rejected=Number(test.rejected_count||0);
 const suppressed=Number(test.suppressed_count||candidates.filter(candidate=>candidate.suppressed_by_error_container).length);
 const accepted=Math.max(0,total-rejected-suppressed);
 const gate=test.rejection_enabled?"open-set gate active":"open-set gate unavailable · retrain required";
 $("test_diagnostics_summary").textContent=hideRejected
  ?total+" candidates · "+accepted+" accepted · "+suppressed+" inside ERROR · "+(rejected+suppressed)+" hidden · "+gate
  :total+" candidates · "+accepted+" accepted · "+rejected+" rejected · "+suppressed+" inside ERROR · "+gate;
 if(!candidates.length){
  list.innerHTML='<div class="test-candidate-empty">No colour candidates in this frame. Red/blue proposal mask is empty.</div>';
  return;
 }
 if(!visibleCandidates.length){
  list.innerHTML='<div class="test-candidate-empty">'+
   (hideRejected
    ?(rejected+suppressed)+" candidate(s) hidden. Turn off the filter to inspect them."
    :"No candidates to display.")+
   '</div>';
  return;
 }
 const sequence=Number(test.frame_sequence||0);
 list.innerHTML=visibleCandidates.map(candidate=>{
  const index=Number(candidate.index);
  const label=htmlEscape(candidate.predicted_text||"UNKNOWN");
  const nearest=candidate.nearest_text?(" · nearest "+htmlEscape(candidate.nearest_text)):"";
  const ratio=candidate.distance_ratio!==null&&candidate.distance_ratio!==undefined
   ?(" · novelty "+Number(candidate.distance_ratio).toFixed(2)+"× limit"):"";
  const reason=htmlEscape(candidate.rejection_reason||"no detail");
  const area=Number(candidate.area||0);
  const aspect=Number(candidate.aspect_ratio||0).toFixed(2);
  const solidity=Number(candidate.solidity||0).toFixed(2);
  const fill=Number(candidate.fill_ratio||0).toFixed(2);
  const color=htmlEscape(candidate.dominant_color||"unknown");
  const red=(Number(candidate.red_fraction||0)*100).toFixed(0);
  const blue=(Number(candidate.blue_fraction||0)*100).toFixed(0);
  const saturation=Number(candidate.mean_saturation||0).toFixed(0);
  const value=Number(candidate.mean_value||0).toFixed(0);
  const acceptedFlag=!!candidate.accepted;
  const suppressed=!!candidate.suppressed_by_error_container;
  const rowState=acceptedFlag?"accepted":(suppressed?"suppressed":"rejected");
  const rowLabel=acceptedFlag?"ACCEPT ": (suppressed?"SUPPRESSED ":"REJECT ");
  const canSave=Number(candidate.predicted_label||0)>0;
  const saved=!!candidate.saved_as_error;
  return '<div class="test-candidate-row '+rowState+'">'+
   '<img class="test-candidate-thumb" loading="lazy" src="/api/test/candidate/'+sequence+'/'+index+'.jpg" alt="Candidate crop '+index+'">'+
   '<div class="test-candidate-main"><strong>#'+index+' · '+rowLabel+label+
   ' · '+color+' · area '+Math.round(area)+'</strong><small>'+reason+nearest+ratio+
   ' · shape AR/solidity/fill '+aspect+'/'+solidity+'/'+fill+' · red '+red+'% / blue '+blue+'% · S '+saturation+' V '+value+'</small></div>'+
   (canSave?'<button type="button" class="test-candidate-action" data-save-negative="'+index+
    '" data-frame-sequence="'+sequence+'" '+(saved?'disabled':'')+'>'+
    (saved?"Saved as ERROR":"Save as ERROR")+'</button>':'<span class="test-candidate-empty">Background</span>')+
   '</div>';
 }).join("");
}
async function api(url, options={}){
 const response=await fetch(url,{cache:"no-store",...options});
 const type=response.headers.get("content-type")||"";
 const payload=type.includes("application/json")?await response.json():null;
 if(!response.ok)throw new Error(payload?.message||("Request failed ("+response.status+")"));
 if(payload&&payload.success===false)throw new Error(payload.message||"Request failed");
 return payload;
}
async function post(url,body){
 return api(url,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
}
function updateCameraState(status){
 const c=status.camera||{},stream=status.stream||{};
 const ready=!!c.frame_sequence;
 $("camera_dot").className="dot "+(ready?"ok":(c.last_error?"err":"warn"));
 $("camera_state").textContent=ready?"Camera live":(c.last_error?"Camera error":"Connecting camera");
 const res=c.resolution||[];
 $("resolution_meta").textContent=res.length===2&&res[0]?" "+res[0]+" × "+res[1]:"";
 const previewFps=Number(stream.preview_encoded_fps||0);
 const previewLimit=Number(stream.preview_fps_limit||0);
 $("camera_fps").textContent=(previewFps>0?previewFps:previewLimit||c.measured_fps||c.requested_fps||0).toFixed(1);
 $("total_count").textContent=(status.sample_count||0)+" samples";
}
function releaseFramePin(sequence){
 if(!Number.isInteger(Number(sequence))||Number(sequence)<=0)return;
 fetch("/api/frame/"+Number(sequence)+"/pin",{method:"DELETE",cache:"no-store"}).catch(()=>{});
}
async function pollFrame(){
 if(frameBusy||document.hidden||drawing||selection){frameTimer=setTimeout(pollFrame,framePollIntervalMs);return;}
 frameBusy=true;
 const requestingTestFrame=testMode;
 try{
  const endpoint=requestingTestFrame?"/api/test/frame.jpg":"/api/frame.jpg";
  const response=await fetch(endpoint+"?t="+Date.now(),{cache:"no-store"});
  if(!response.ok){
   if(requestingTestFrame&&response.status===503){
    $("frame_meta").textContent="Test Mode · analysing…";
    throw new Error("Waiting for the first analysed frame.");
   }
   throw new Error(requestingTestFrame?"Test Mode frame is unavailable.":"Camera frame is not ready.");
  }
  const blob=await response.blob();
  const sequence=Number(response.headers.get("X-Frame-Sequence"));
  if(!Number.isFinite(sequence)||sequence<=0)throw new Error("Camera returned an invalid frame sequence.");
  const width=Number(response.headers.get("X-Frame-Width"))||frameWidth;
  const height=Number(response.headers.get("X-Frame-Height"))||frameHeight;
  const detectionCount=Number(response.headers.get("X-Detection-Count")||0);
  const candidateCount=Number(response.headers.get("X-Candidate-Count")||0);
  const rejectedCount=Number(response.headers.get("X-Rejected-Count")||0);
  const rejectionEnabled=response.headers.get("X-Rejection-Enabled")==="1";
  const testFps=Number(response.headers.get("X-Test-FPS")||0);
  const previewFps=Number(response.headers.get("X-Preview-FPS")||8);
  const safePreviewFps=Number.isFinite(previewFps)?Math.max(1,Math.min(30,previewFps)):8;
  const effectiveFps=requestingTestFrame&&testFps>0
   ?Math.min(safePreviewFps,testFps):safePreviewFps;
  framePollIntervalMs=Math.max(50,Math.round(1000/Math.max(1,effectiveFps)));
  const nextUrl=URL.createObjectURL(blob);
  const image=$("camera_frame");
  image.onload=()=>{
   // A JPEG request may finish after the user starts drawing. Never replace
   // the visible source frame while a crop is being made.
   if(
    requestingTestFrame!==testMode
    || drawing
    || selection&&!requestingTestFrame
    || (frameSequence&&sequence<frameSequence)
   ){
    URL.revokeObjectURL(nextUrl);
    if(Number(sequence)!==Number(selectionSequence))releaseFramePin(sequence);
    return;
   }
   const oldUrl=frameObjectUrl;
   const previousSequence=frameSequence;
   frameObjectUrl=nextUrl;
   $("frame_placeholder").style.display="none";
   frameSequence=sequence;
   if(previousSequence&&previousSequence!==sequence&&!selection){
    releaseFramePin(previousSequence);
   }
   if(width&&height){frameWidth=width;frameHeight=height;}
   const canvas=$("selection_canvas");
   if(canvas.width!==frameWidth||canvas.height!==frameHeight){canvas.width=frameWidth;canvas.height=frameHeight;}
   syncCanvasRect();
   $("frame_dimensions").textContent=frameWidth+" × "+frameHeight;
   $("frame_sequence").textContent=String(sequence);
   $("frame_meta").textContent=requestingTestFrame
    ?"TEST · "+detectionCount+" detection"+(detectionCount===1?"":"s")
    :"Frame #"+sequence;
   if(requestingTestFrame){
    $("test_summary").innerHTML="Test <b>"+detectionCount+" accepted · "+rejectedCount+
     " rejected / "+candidateCount+" candidates"+(rejectionEnabled?"":" · no rejector")+"</b>";
    if(testFps>0)$("camera_fps").textContent=testFps.toFixed(1);
   }else{
    $("test_summary").innerHTML="Test <b>off</b>";
   }
   drawSelection();
   if(oldUrl)URL.revokeObjectURL(oldUrl);
  };
  image.onerror=()=>{
   URL.revokeObjectURL(nextUrl);
   if(Number(sequence)!==Number(selectionSequence))releaseFramePin(sequence);
  };
  image.src=nextUrl;
 }catch(error){
  if(!requestingTestFrame&&!$("camera_frame").naturalWidth)$("frame_placeholder").style.display="grid";
 }finally{
  frameBusy=false;frameTimer=setTimeout(pollFrame,framePollIntervalMs);
 }
}
function syncCanvasRect(){
 const image=$("camera_frame"),shell=$("frame_shell"),canvas=$("selection_canvas");
 const sourceWidth=frameWidth||image.naturalWidth,sourceHeight=frameHeight||image.naturalHeight;
 if(!sourceWidth||!sourceHeight)return;
 const availableHeight=Math.max(1,shell.clientHeight-12);
 const scale=Math.min(shell.clientWidth/sourceWidth,availableHeight/sourceHeight);
 const displayWidth=sourceWidth*scale,displayHeight=sourceHeight*scale;
 image.style.width=displayWidth+"px";image.style.height=displayHeight+"px";
 const imageRect=image.getBoundingClientRect(),shellRect=shell.getBoundingClientRect();
 canvas.style.left=(imageRect.left-shellRect.left-shell.clientLeft)+"px";
 canvas.style.top=(imageRect.top-shellRect.top-shell.clientTop)+"px";
 canvas.style.right="auto";canvas.style.bottom="auto";
 canvas.style.width=imageRect.width+"px";canvas.style.height=imageRect.height+"px";
 const targetWidth=frameWidth||image.naturalWidth,targetHeight=frameHeight||image.naturalHeight;
 if(canvas.width!==targetWidth)canvas.width=targetWidth;
 if(canvas.height!==targetHeight)canvas.height=targetHeight;
}
function canvasPoint(event){
 const rect=$("selection_canvas").getBoundingClientRect();
 return {
  x:Math.max(0,Math.min(frameWidth,(event.clientX-rect.left)*frameWidth/rect.width)),
  y:Math.max(0,Math.min(frameHeight,(event.clientY-rect.top)*frameHeight/rect.height))
 };
}
function drawSelection(){
 const canvas=$("selection_canvas"),ctx=canvas.getContext("2d");
 if(!ctx)return;
 ctx.clearRect(0,0,canvas.width,canvas.height);
 const cancelButton=$("cancel_crop");
 if(!selection){
  $("save_sample").disabled=true;
  cancelButton.classList.remove("visible");
  cancelButton.disabled=true;
  $("selection_info").textContent="No selection yet. Drag on the frame to create a crop.";
  return;
 }
 const x=Math.min(selection.x1,selection.x2),y=Math.min(selection.y1,selection.y2);
 const w=Math.abs(selection.x2-selection.x1),h=Math.abs(selection.y2-selection.y1);
 ctx.fillStyle="rgba(65,201,232,.13)";ctx.fillRect(x,y,w,h);
 ctx.strokeStyle="#4be0f2";ctx.lineWidth=Math.max(2,canvas.width/700);ctx.setLineDash([8,5]);
 ctx.strokeRect(x,y,w,h);ctx.setLineDash([]);
 const handles=[[x,y],[x+w,y],[x,y+h],[x+w,y+h]];
 ctx.fillStyle="#f5fbff";handles.forEach(([px,py])=>{ctx.beginPath();ctx.arc(px,py,Math.max(3,canvas.width/240),0,Math.PI*2);ctx.fill();});
 const valid=w>=20&&h>=20&&Number.isInteger(selectionSequence)&&selectionSequence>0;
 $("save_sample").disabled=!valid;
 cancelButton.classList.add("visible");
 cancelButton.disabled=false;
 if(!valid){
  $("selection_info").textContent="Selection is too small. Drag a larger rectangle (at least 20 × 20 source pixels).";
 }else{
  $("selection_info").textContent=Math.round(w)+" × "+Math.round(h)+
   " px selected · "+(selectedLabel===0?"ERROR / hard negative":("Class "+selectedLabel))+
   " · frame #"+selectionSequence;
 }
}
$("selection_canvas").addEventListener("pointerdown",(event)=>{
 if(!frameWidth||!frameHeight||!Number.isInteger(frameSequence)||frameSequence<=0)return;
 event.preventDefault();$("selection_canvas").setPointerCapture(event.pointerId);
 if(selection)clearSelection(false);
 drawing=true;dragStart=canvasPoint(event);selectionSequence=frameSequence;
 // No asynchronous pin request is needed. The server keeps a small JPEG
 // snapshot cache keyed by the exact frame sequence sent to this browser.
 selection={x1:dragStart.x,y1:dragStart.y,x2:dragStart.x,y2:dragStart.y};drawSelection();
});
$("selection_canvas").addEventListener("pointermove",(event)=>{
 if(!drawing||!dragStart)return;
 const point=canvasPoint(event);selection.x2=point.x;selection.y2=point.y;drawSelection();
});
function finishSelection(event){
 if(!drawing)return;drawing=false;
 if(event&&dragStart){const point=canvasPoint(event);selection.x2=point.x;selection.y2=point.y;}
 dragStart=null;drawSelection();
}
$("selection_canvas").addEventListener("pointerup",finishSelection);
$("selection_canvas").addEventListener("pointercancel",finishSelection);
function resumeLiveStream(){
 if(document.hidden)return;
 clearTimeout(frameTimer);
 pollFrame();
}
function clearSelection(releasePin=true){
 const sequenceToRelease=selectionSequence||frameSequence;
 drawing=false;dragStart=null;selection=null;selectionSequence=null;
 if(releasePin&&sequenceToRelease)releaseFramePin(sequenceToRelease);
 drawSelection();
}
$("clear_selection").onclick=()=>{
 clearSelection();
 resumeLiveStream();
};
$("cancel_crop").onclick=()=>{
 clearSelection();
 banner("Crop cancelled. Live camera resumed.","info");
 resumeLiveStream();
};
$("padding").addEventListener("input",()=>{$("padding_value").textContent=$("padding").value+"%";});
function chooseLabel(value){
 selectedLabel=Number(value);
 document.querySelectorAll(".label-choice").forEach(button=>button.classList.toggle("active",Number(button.dataset.label)===selectedLabel));
 drawSelection();
}
document.querySelectorAll(".label-choice").forEach(button=>button.addEventListener("click",()=>chooseLabel(button.dataset.label)));
$("save_sample").onclick=async()=>{
 if(!selection||!selectionSequence||$("save_sample").disabled)return;
 const bbox={x1:Math.min(selection.x1,selection.x2),y1:Math.min(selection.y1,selection.y2),x2:Math.max(selection.x1,selection.x2),y2:Math.max(selection.y1,selection.y2)};
 const button=$("save_sample");button.disabled=true;button.textContent="Saving crop…";
 try{
  const result=await post("/api/samples",{
   class_id:selectedLabel,frame_sequence:selectionSequence,bbox,
   technique:$("technique").value,lighting:$("lighting").value,
   view_angle:$("view_angle").value,padding_percent:Number($("padding").value),
   note:$("note").value
  });
  banner(result.message||"Sample saved.","success");$("note").value="";
  clearSelection();resumeLiveStream();await refreshGallery();
 }catch(error){banner(error.message,"error");}
 finally{button.innerHTML='Save selected crop <span>↗</span>';drawSelection();}
};

function renderFolders(){
 const rail=$("folder_rows");rail.innerHTML="";
 folders.forEach(folder=>{
  const button=document.createElement("button");button.className="folder-row"+(activeFolder===folder.class_id?" active":"");
  button.dataset.folder=folder.class_id;
  const icon=document.createElement("span");icon.className="folder-icon";icon.textContent="📁";
  const name=document.createElement("span");name.className="folder-name";name.textContent=folder.class_id+" · "+folder.label;
  const count=document.createElement("span");count.className="folder-count";count.textContent=folder.count;
  button.append(icon,name,count);button.onclick=()=>openFolder(folder.class_id);rail.appendChild(button);
 });
 $("all_count").textContent=folders.reduce((sum,item)=>sum+item.count,0);
 document.querySelector('[data-folder="all"]').classList.toggle("active",activeFolder===null);
}
function openFolder(classId){
 activeFolder=Number(classId);activeView="large";pageIndex=0;
 document.querySelectorAll(".view-btn").forEach(b=>b.classList.toggle("active",b.dataset.view===activeView));
 refreshGallery();
}
function selectAll(){
 activeFolder=null;activeView="large";pageIndex=0;
 document.querySelectorAll(".view-btn").forEach(b=>b.classList.toggle("active",b.dataset.view===activeView));
 refreshGallery();
}
document.querySelector('[data-folder="all"]').onclick=selectAll;
function makeEmpty(title,detail){
 const el=document.createElement("div");el.className="empty-state";
 const strong=document.createElement("strong");strong.textContent=title;
 const span=document.createElement("span");span.textContent=detail;
 el.append(strong,span);return el;
}
function renderFolderCards(){
 const content=$("gallery_content");content.innerHTML="";
 const grid=document.createElement("div");grid.className="folder-grid";
 folders.forEach(folder=>{
  const button=document.createElement("button");button.className="folder-card";
  const preview=document.createElement("div");preview.className="folder-preview";
  if(folder.preview_url){
   const img=document.createElement("img");img.src=folder.preview_url;img.loading="lazy";img.alt=folder.label+" preview";preview.appendChild(img);
  }else{const empty=document.createElement("div");empty.className="empty-folder";empty.textContent="📁";preview.appendChild(empty);}
  const info=document.createElement("div");info.className="folder-card-info";
  const left=document.createElement("strong");left.textContent=folder.class_id+" · "+folder.label;
  const right=document.createElement("small");right.textContent=folder.count+" items";
  info.append(left,right);button.append(preview,info);button.onclick=()=>openFolder(folder.class_id);grid.appendChild(button);
 });
 content.appendChild(grid);
}
function sampleSearchText(item){
 const m=item.metadata||{};
 return [item.filename,item.label,m.note,m.technique_label,m.lighting_label,m.view_angle_label].join(" ").toLowerCase();
}
function sampleDate(item){
 const value=(item.metadata||{}).created_at||"";
 return value?new Date(value).toLocaleString():"—";
}
function sampleKey(item){return String(item.class_id)+"/"+item.filename;}
function filteredSamplesForSelection(){
 if(activeView==="folders"&&activeFolder===null)return [];
 return samples;
}
function updateFileSelectionToolbar(){
 const count=selectedSamples.size;
 const filtered=filteredSamplesForSelection();
 $("selection_status").innerHTML="<strong>"+count+"</strong> selected";
 $("clear_file_selection").disabled=count===0;
 $("review_bulk_delete").disabled=count===0||bulkDeleteBusy;
 $("review_bulk_move").disabled=count===0||bulkMoveBusy||bulkDeleteBusy;
 const selectionQueryKey=String(activeFolder===null?"all":activeFolder)+"|"+$("gallery_search").value.trim().toLowerCase();
 $("select_all_filtered").disabled=sampleTotal===0||selectedAllMatchingKey===selectionQueryKey;
}
function renderCurrentGalleryView(){
 if(activeView==="folders"&&activeFolder===null){
  renderFolderCards();
  updateFileSelectionToolbar();
 }else{
  renderSamples();
 }
}
function changeSampleSelection(item,checked,event){
 selectedAllMatchingKey=null;
 const key=sampleKey(item),filtered=filteredSamplesForSelection();
 const anchorIndex=selectionAnchorKey?filtered.findIndex(candidate=>sampleKey(candidate)===selectionAnchorKey):-1;
 const itemIndex=filtered.findIndex(candidate=>sampleKey(candidate)===key);
 if(event&&event.shiftKey&&anchorIndex>=0&&itemIndex>=0){
  const start=Math.min(anchorIndex,itemIndex),end=Math.max(anchorIndex,itemIndex);
  filtered.slice(start,end+1).forEach(candidate=>{
   const candidateKey=sampleKey(candidate);
   if(checked)selectedSamples.set(candidateKey,candidate);
   else selectedSamples.delete(candidateKey);
  });
 }else if(checked){
  selectedSamples.set(key,item);
 }else{
  selectedSamples.delete(key);
 }
 selectionAnchorKey=key;
 updateFileSelectionToolbar();
 renderCurrentGalleryView();
}
function makeSampleCheckbox(item){
 const checkbox=document.createElement("input");
 checkbox.type="checkbox";checkbox.className="sample-select sample-list-select";
 checkbox.checked=selectedSamples.has(sampleKey(item));
 checkbox.setAttribute("aria-label","Select "+item.filename);
 let clickEvent=null;
 checkbox.addEventListener("click",event=>{event.stopPropagation();clickEvent=event;});
 checkbox.addEventListener("change",()=>{
  changeSampleSelection(item,checkbox.checked,clickEvent);
  clickEvent=null;
 });
 return checkbox;
}
function activateSample(item,event){
 if(event&&(event.ctrlKey||event.metaKey||event.shiftKey)){
  changeSampleSelection(item,!selectedSamples.has(sampleKey(item)),event);
  return;
 }
 openSample(item);
}
async function selectAllFilteredSamples(){
 if(activeView==="folders"&&activeFolder===null)return;
 const button=$("select_all_filtered");
 button.disabled=true;
 try{
  const params=new URLSearchParams();
  if(activeFolder!==null)params.set("class_id",String(activeFolder));
  const query=$("gallery_search").value.trim();
  if(query)params.set("q",query);
  const result=await api("/api/sample-refs?"+params.toString());
  const references=result.samples||[];
  references.forEach(item=>selectedSamples.set(sampleKey(item),item));
  selectedAllMatchingKey=String(activeFolder===null?"all":activeFolder)+"|"+query.toLowerCase();
  if(references.length)selectionAnchorKey=sampleKey(references[references.length-1]);
  banner("Selected "+references.length+" matching sample(s).","success");
  updateFileSelectionToolbar();
  renderCurrentGalleryView();
 }catch(error){
  banner("Could not select matching samples: "+error.message,"error");
 }finally{
  updateFileSelectionToolbar();
 } 
}
function clearFileSelection(){
 selectedSamples.clear();selectionAnchorKey=null;selectedAllMatchingKey=null;
 updateFileSelectionToolbar();
 renderCurrentGalleryView();
}
function renderLarge(items){
 const grid=document.createElement("div");grid.className="sample-grid";
 items.forEach(item=>{
  const key=sampleKey(item);
  const card=document.createElement("div");card.className="sample-card"+(selectedSamples.has(key)?" selected":"");card.tabIndex=0;
  const thumb=document.createElement("div");thumb.className="sample-thumb";
  const image=document.createElement("img");image.src=item.url;image.loading="lazy";image.alt=item.filename;thumb.append(image,makeSampleCheckbox(item));
  const info=document.createElement("div");info.className="sample-info";
  const name=document.createElement("div");name.className="sample-name";name.textContent=item.filename;
  const meta=document.createElement("div");meta.className="sample-meta";meta.textContent=item.label+" · "+((item.metadata||{}).lighting_label||"Not specified");
  info.append(name,meta);card.append(thumb,info);card.onclick=event=>activateSample(item,event);
  card.onkeydown=e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();openSample(item);}};
  grid.appendChild(card);
 });
 return grid;
}
function renderList(items){
 const list=document.createElement("div");list.className="sample-list";
 items.forEach(item=>{
  const row=document.createElement("div");row.className="sample-list-row compact"+(selectedSamples.has(sampleKey(item))?" selected":"");
  const name=document.createElement("span");name.textContent="▧  "+item.filename;
  const label=document.createElement("span");label.className="muted";label.textContent=item.label;
  const selection=makeSampleCheckbox(item);selection.className="sample-list-select";
  row.append(selection,name,label);row.onclick=event=>activateSample(item,event);list.appendChild(row);
 });
 return list;
}
function renderDetails(items){
 const wrap=document.createElement("div");wrap.className="sample-details";
 const table=document.createElement("table");
 table.innerHTML="<thead><tr><th></th><th>Name</th><th>Class</th><th>Technique</th><th>Lighting</th><th>View</th><th>Created</th></tr></thead>";
 const body=document.createElement("tbody");
 items.forEach(item=>{
  const m=item.metadata||{},tr=document.createElement("tr");
  const selectCell=document.createElement("td");selectCell.className="select-cell";selectCell.appendChild(makeSampleCheckbox(item));tr.appendChild(selectCell);
  [item.filename,item.label,m.technique_label||"—",m.lighting_label||"—",m.view_angle_label||"—",sampleDate(item)].forEach(value=>{
   const td=document.createElement("td");td.textContent=value;tr.appendChild(td);
  });
  tr.onclick=event=>activateSample(item,event);body.appendChild(tr);
 });
 table.appendChild(body);wrap.appendChild(table);return wrap;
}
function renderDeleteReview(){
 const list=$("delete_review_list");list.innerHTML="";
 const queued=Array.from(selectedSamples.values());
 $("delete_review_count").textContent=String(queued.length);
 $("confirm_bulk_delete").disabled=queued.length===0||bulkDeleteBusy;
 $("delete_review_close").disabled=bulkDeleteBusy;
 $("cancel_bulk_delete").disabled=bulkDeleteBusy;
 $("confirm_bulk_delete").textContent=bulkDeleteBusy?"Deleting…":"Delete "+queued.length+" selected file"+(queued.length===1?"":"s");
 queued.forEach(item=>{
  const row=document.createElement("div");row.className="delete-review-row";
  const image=document.createElement("img");image.src=item.url;image.alt=item.filename;image.loading="lazy";
  const copy=document.createElement("div");copy.className="delete-review-copy";
  const filename=document.createElement("strong");filename.textContent=item.filename;
  const details=document.createElement("small");details.textContent=item.class_id+" · "+item.label+" · "+(Number(item.size_bytes||0)/1024).toFixed(1)+" KB";
  copy.append(filename,details);
  const remove=document.createElement("button");remove.className="queue-remove";remove.type="button";remove.textContent="Remove";remove.disabled=bulkDeleteBusy;
  remove.onclick=()=>{
   selectedSamples.delete(sampleKey(item));
   updateFileSelectionToolbar();
   renderDeleteReview();
   renderCurrentGalleryView();
  };
  row.append(image,copy,remove);list.appendChild(row);
 });
 if(!queued.length)list.appendChild(makeEmpty("Nothing in the deletion list","Close this window and select the files you want to remove."));
}
function openDeleteReview(){
 if(!selectedSamples.size)return;
 renderDeleteReview();
 $("delete_review_modal").classList.add("show");
}
function closeDeleteReview(force=false){
 if(bulkDeleteBusy&&!force)return;
 $("delete_review_modal").classList.remove("show");
}
async function confirmBulkDelete(){
 if(bulkDeleteBusy||!selectedSamples.size)return;
 const requested=Array.from(selectedSamples.values()).map(item=>({
  class_id:item.class_id,filename:item.filename
 }));
 bulkDeleteBusy=true;updateFileSelectionToolbar();renderDeleteReview();
 try{
  const result=await post("/api/samples/bulk-delete",{samples:requested});
  const deleted=result.deleted||[];
  deleted.forEach(item=>selectedSamples.delete(String(item.class_id)+"/"+item.filename));
  selectionAnchorKey=null;
  closeDeleteReview(true);
  banner(result.message||("Deleted "+deleted.length+" samples."),"success");
  await refreshGallery();
 }catch(error){
  banner(error.message,"error");
 }finally{
  bulkDeleteBusy=false;
  updateFileSelectionToolbar();
  if($("delete_review_modal").classList.contains("show"))renderDeleteReview();
 }
}
function selectedMoveTargetLabel(){
 const option=$("move_target_class").selectedOptions[0];
 return option?option.textContent:"selected class";
}
function renderMoveReview(){
 const list=$("move_review_list");list.innerHTML="";
 const queued=Array.from(selectedSamples.values());
 const targetLabel=selectedMoveTargetLabel();
 $("move_review_count").textContent=String(queued.length);
 $("move_target_hint").textContent="Destination: "+targetLabel+". Every moved sample will receive this class ID and label in its JSON metadata.";
 $("confirm_bulk_move").disabled=queued.length===0||bulkMoveBusy||bulkDeleteBusy;
 $("move_review_close").disabled=bulkMoveBusy;
 $("cancel_bulk_move").disabled=bulkMoveBusy;
 $("move_target_class").disabled=bulkMoveBusy;
 $("confirm_bulk_move").textContent=bulkMoveBusy?"Moving…":"Move "+queued.length+" selected file"+(queued.length===1?"":"s");
 queued.forEach(item=>{
  const row=document.createElement("div");row.className="delete-review-row";
  const image=document.createElement("img");image.src=item.url;image.alt=item.filename;image.loading="lazy";
  const copy=document.createElement("div");copy.className="delete-review-copy";
  const filename=document.createElement("strong");filename.textContent=item.filename;
  const details=document.createElement("small");details.textContent=item.class_id+" · "+item.label+" · "+(Number(item.size_bytes||0)/1024).toFixed(1)+" KB";
  copy.append(filename,details);
  const remove=document.createElement("button");remove.className="queue-remove";remove.type="button";remove.textContent="Remove";remove.disabled=bulkMoveBusy;
  remove.onclick=()=>{
   selectedSamples.delete(sampleKey(item));
   updateFileSelectionToolbar();
   renderMoveReview();
   renderCurrentGalleryView();
  };
  row.append(image,copy,remove);list.appendChild(row);
 });
 if(!queued.length)list.appendChild(makeEmpty("Nothing in the move list","Close this window and select the files you want to move."));
}
function openMoveReview(){
 if(!selectedSamples.size||bulkDeleteBusy||bulkMoveBusy)return;
 const queued=Array.from(selectedSamples.values());
 const candidate=[0,1,2,3,4,5].find(id=>!queued.some(item=>Number(item.class_id)===id));
 const fallback=queued.length?(Number(queued[0].class_id)+1)%6:1;
 $("move_target_class").value=String(candidate===undefined?fallback:candidate);
 renderMoveReview();
 $("move_review_modal").classList.add("show");
}
function closeMoveReview(force=false){
 if(bulkMoveBusy&&!force)return;
 $("move_review_modal").classList.remove("show");
}
async function confirmBulkMove(){
 if(bulkMoveBusy||bulkDeleteBusy||!selectedSamples.size)return;
 const requested=Array.from(selectedSamples.values()).map(item=>({
  class_id:item.class_id,filename:item.filename
 }));
 const targetClassId=Number($("move_target_class").value);
 if(!Number.isInteger(targetClassId)||targetClassId<0||targetClassId>5){
  banner("Choose a valid destination class.","error");return;
 }
 bulkMoveBusy=true;updateFileSelectionToolbar();renderMoveReview();
 try{
  const result=await post("/api/samples/bulk-move",{
   samples:requested,target_class_id:targetClassId
  });
  const moved=result.moved||[];
  selectedSamples.clear();selectionAnchorKey=null;selectedAllMatchingKey=null;
  closeMoveReview(true);
  activeFolder=targetClassId;activeView="large";pageIndex=0;
  document.querySelectorAll(".view-btn").forEach(button=>button.classList.toggle("active",button.dataset.view===activeView));
  banner(result.message||("Moved "+moved.length+" samples."),"success");
  await refreshGallery();
 }catch(error){
  banner(error.message,"error");
 }finally{
  bulkMoveBusy=false;
  updateFileSelectionToolbar();
  if($("move_review_modal").classList.contains("show"))renderMoveReview();
 }
}
function renderPagination(total){
 const pages=Math.max(1,Math.ceil(total/pageSize));
 $("page_label").textContent=total?("Page "+(pageIndex+1)+" of "+pages+" · "+total+" items"):"0 items";
 $("page_prev").disabled=pageIndex<=0;
 $("page_next").disabled=pageIndex>=pages-1;
}
function renderSamples(){
 const content=$("gallery_content");content.innerHTML="";
 const visible=samples;
 updateFileSelectionToolbar();
 $("gallery_summary").textContent=sampleTotal+" items";
 $("gallery_path").innerHTML="<b>Dataset</b> / "+(activeFolder===null?"All samples":(activeFolder+" · "+(folders.find(f=>f.class_id===activeFolder)?.label||"Class")));
 if(!visible.length){content.appendChild(makeEmpty("No samples in this view","Draw and save a crop, or choose another folder."));renderPagination(sampleTotal);return;}
 if(activeView==="large")content.appendChild(renderLarge(visible));
 else if(activeView==="details")content.appendChild(renderDetails(visible));
 else content.appendChild(renderList(visible));
 renderPagination(sampleTotal);
}
async function refreshGallery(){
 const requestId=++galleryRequestId;
 galleryLoading=true;
 const query=$("gallery_search").value.trim();
 const params=new URLSearchParams({
  offset:String(pageIndex*pageSize),
  limit:String(pageSize)
 });
 if(activeFolder!==null)params.set("class_id",String(activeFolder));
 if(query)params.set("q",query);
 try{
  const [folderData,sampleData]=await Promise.all([
   api("/api/folders"),
   activeView==="folders"&&activeFolder===null
    ?Promise.resolve({samples:[],total:0})
    :api("/api/samples?"+params.toString())
  ]);
  if(requestId!==galleryRequestId)return;
  folders=folderData.folders||[];
  samples=sampleData.samples||[];
  sampleTotal=Number(sampleData.total||0);
  renderFolders();
  if(activeView==="folders"&&activeFolder===null){
   $("gallery_path").innerHTML="<b>Dataset</b> / Folders";
   $("gallery_summary").textContent=folders.length+" folders";
   renderFolderCards();
   renderPagination(folders.length);
  }else renderSamples();
  updateFileSelectionToolbar();
  $("total_count").textContent=folders.reduce((sum,item)=>sum+item.count,0)+" samples";
 }catch(error){
  if(requestId===galleryRequestId)banner(error.message,"error");
 }finally{
  if(requestId===galleryRequestId)galleryLoading=false;
 } 
}
$("refresh_gallery").onclick=refreshGallery;
async function loadCollectorSettings(){
 try{
  const result=await api("/api/collector/settings");
  const value=Number(result.settings?.start_index??1);
  $("start_index").value=String(value);
  $("start_index_hint").textContent="Apply renumbers existing images from "+value+"; new captures continue afterward.";
 }catch(error){banner("Could not load image numbering settings: "+error.message,"error");}
}
async function applyStartIndex(){
 if(datasetManagementBusy)return;
 const raw=$("start_index").value.trim();
 if(!/^\d+$/.test(raw)){
  banner("Enter a non-negative whole number for image numbering.","error");
  return;
 }
 const value=Number(raw);
 if(!Number.isSafeInteger(value)||value<0||value>9999999999){
  banner("Image number must be between 0 and 9,999,999,999.","error");
  return;
 }
 const count=folders.reduce((total,item)=>total+Number(item.count||0),0);
 if(count>0&&!window.confirm(
  "Renumber all "+count+" existing images starting at "+value+"? "+
  "Filenames and metadata filenames will change, but image contents and class folders will stay the same."
 ))return;
 datasetManagementBusy=true;
 const button=$("apply_start_index");
 button.disabled=true;button.textContent="Applying…";
 try{
  const result=await api("/api/collector/settings",{
   method:"PUT",
   headers:{"Content-Type":"application/json"},
   body:JSON.stringify({start_index:value})
  });
  $("start_index").value=String(result.settings.start_index);
  $("start_index_hint").textContent=
   "Renumbered "+Number(result.settings.renumbered_count||0)+
   " existing images; next capture will use "+Number(result.settings.next_index??value)+".";
  selectedSamples.clear();selectionAnchorKey=null;selectedAllMatchingKey=null;
  selectedSample=null;closeModal();closeDeleteReview(true);closeMoveReview(true);
  activeFolder=null;activeView="folders";pageIndex=0;
  $("gallery_search").value="";
  document.querySelectorAll(".view-btn").forEach(item=>item.classList.toggle("active",item.dataset.view==="folders"));
  await refreshGallery();
  banner(result.message||"Image numbering applied to the existing dataset.","success");
 }catch(error){banner(error.message,"error");}
 finally{datasetManagementBusy=false;button.disabled=false;button.textContent="Apply";}
}
function downloadDatasetZip(){
 const link=document.createElement("a");
 link.href="/api/dataset/export.zip";
 link.download="traffic-sign-dataset.zip";
 link.style.display="none";
 document.body.appendChild(link);link.click();link.remove();
}
async function deleteAllDatasetSamples(){
 if(datasetManagementBusy)return;
 const count=folders.reduce((total,item)=>total+Number(item.count||0),0);
 if(count===0){banner("The dataset is already empty.","info");return;}
 if(!window.confirm("Permanently delete all "+count+" collected images and their metadata? This cannot be undone."))return;
 datasetManagementBusy=true;
 const button=$("delete_all_samples");
 button.disabled=true;button.textContent="Deleting…";
 try{
  const result=await post("/api/samples/delete-all",{confirm:true});
  selectedSamples.clear();selectionAnchorKey=null;selectedAllMatchingKey=null;
  selectedSample=null;closeModal();closeDeleteReview(true);closeMoveReview(true);
  activeFolder=null;activeView="folders";pageIndex=0;
  $("gallery_search").value="";
  document.querySelectorAll(".view-btn").forEach(item=>item.classList.toggle("active",item.dataset.view==="folders"));
  await refreshGallery();
  banner(result.message||("Deleted "+Number(result.deleted_count||0)+" samples."),"success");
 }catch(error){banner(error.message,"error");}
 finally{datasetManagementBusy=false;button.disabled=false;button.textContent="Delete all samples";}
}
$("apply_start_index").onclick=applyStartIndex;
$("start_index").addEventListener("keydown",event=>{if(event.key==="Enter")applyStartIndex();});
$("download_dataset_zip").onclick=downloadDatasetZip;
$("delete_all_samples").onclick=deleteAllDatasetSamples;

function goDatasetHome(){
 activeFolder=null;activeView="folders";pageIndex=0;
 $("gallery_search").value="";
 document.querySelectorAll(".view-btn").forEach(button=>button.classList.toggle("active",button.dataset.view==="folders"));
 refreshGallery();
}
$("gallery_home").onclick=goDatasetHome;
document.querySelectorAll(".view-btn").forEach(button=>button.addEventListener("click",()=>{
 activeView=button.dataset.view;
 if(activeView==="folders")activeFolder=null;
 pageIndex=0;document.querySelectorAll(".view-btn").forEach(b=>b.classList.toggle("active",b===button));
 refreshGallery();
}));
$("gallery_search").addEventListener("input",()=>{
 clearTimeout(gallerySearchTimer);
 pageIndex=0;
 if(activeView==="folders"&&activeFolder===null){
  activeView="large";
  document.querySelectorAll(".view-btn").forEach(b=>b.classList.toggle("active",b.dataset.view===activeView));
 }
 gallerySearchTimer=setTimeout(refreshGallery,220);
});
$("page_prev").onclick=()=>{pageIndex=Math.max(0,pageIndex-1);refreshGallery();};
$("page_next").onclick=()=>{pageIndex++;refreshGallery();};

function addMetaCell(parent,label,value,wide=false){
 const cell=document.createElement("div");cell.className="meta-cell"+(wide?" modal-note":"");
 const small=document.createElement("small");small.textContent=label;
 const strong=document.createElement("strong");strong.textContent=value||"—";
 cell.append(small,strong);parent.appendChild(cell);
}
function openSample(item){
 selectedSample=item;$("modal_title").textContent=item.filename;
 $("modal_image").src=item.url+"?t="+Date.now();
 const meta=$("modal_meta");meta.innerHTML="";
 const m=item.metadata||{};
 addMetaCell(meta,"CLASS",item.class_id+" · "+item.label);
 addMetaCell(meta,"FILE SIZE",(item.size_bytes/1024).toFixed(1)+" KB");
 addMetaCell(meta,"TECHNIQUE",m.technique_label||"—");
 addMetaCell(meta,"LIGHTING",m.lighting_label||"—");
 addMetaCell(meta,"VIEW ANGLE",m.view_angle_label||"—");
 addMetaCell(meta,"CROP SIZE",m.crop_width&&m.crop_height?(m.crop_width+" × "+m.crop_height+" px"):"—");
 addMetaCell(meta,"CREATED",sampleDate(item),true);
 addMetaCell(meta,"NOTE",m.note||"—",true);
 $("sample_modal").classList.add("show");
}
function closeModal(){$("sample_modal").classList.remove("show");$("modal_image").removeAttribute("src");selectedSample=null;}
$("modal_close").onclick=closeModal;
$("sample_modal").onclick=e=>{if(e.target===$("sample_modal"))closeModal();};
$("delete_review_close").onclick=()=>closeDeleteReview();
$("cancel_bulk_delete").onclick=()=>closeDeleteReview();
$("delete_review_modal").onclick=e=>{if(e.target===$("delete_review_modal")&&!bulkDeleteBusy)closeDeleteReview();};
$("confirm_bulk_delete").onclick=confirmBulkDelete;
$("move_review_close").onclick=()=>closeMoveReview();
$("cancel_bulk_move").onclick=()=>closeMoveReview();
$("move_review_modal").onclick=e=>{if(e.target===$("move_review_modal")&&!bulkMoveBusy)closeMoveReview();};
$("confirm_bulk_move").onclick=confirmBulkMove;
$("move_target_class").addEventListener("change",renderMoveReview);
$("review_bulk_move").onclick=openMoveReview;
$("select_all_filtered").onclick=selectAllFilteredSamples;
$("clear_file_selection").onclick=clearFileSelection;
$("review_bulk_delete").onclick=openDeleteReview;
$("modal_delete").onclick=async()=>{
 if(!selectedSample)return;
 if(!confirm("Delete "+selectedSample.filename+"?"))return;
 try{await api(selectedSample.url,{method:"DELETE"});selectedSamples.delete(sampleKey(selectedSample));selectedAllMatchingKey=null;updateFileSelectionToolbar();banner("Sample deleted.","success");closeModal();await refreshGallery();}
 catch(error){banner(error.message,"error");}
};
function setTrainingButtonState(running){
 const button=$("train_model");
 button.disabled=running;
 $("directional_rotation_augmentation").disabled=running;
 button.textContent=running?"Training…":"Train SVM";
}
function updateTrainingPanel(training){
 const status=training.status||"idle";
 const running=status==="running";
 const completed=status==="completed";
 const failed=status==="failed";
 const modelAvailable=!!training.model_available;
 const modelType=String(training.model_type||"traffic-sign").toUpperCase();
 $("model_dot").className="dot "+(running?"warn":(modelAvailable?"ok":(failed?"err":"")));
 $("model_state").textContent=running
  ?"Training · "+(training.phase||"Working")
  :(modelAvailable?(modelType+" model ready"):(failed?"Training failed":"Saved model unavailable"));
 const defaultMessage=modelAvailable
  ?"Loaded the saved "+modelType+" model ("+
   String(training.model_feature_version||"legacy feature contract")+
   "). You can use Test Mode without training again."
  :(training.model_load_error||("No compatible saved model found at "+
   String(training.model_path||"the runtime model path")+". Train a model to create one."));
 $("model_message").textContent=running||completed||failed
  ?(training.message||defaultMessage)
  :defaultMessage;
 $("model_sample_count").innerHTML="Samples <b>"+Number(training.sample_count||0)+"</b>";
 const accuracy=training.accuracy;
 const hasAccuracy=accuracy!==null&&accuracy!==undefined&&Number.isFinite(Number(accuracy));
 $("model_accuracy").innerHTML="Accuracy <b>"+(hasAccuracy?((Number(accuracy)*100).toFixed(1)+"%"):"—")+"</b>";
 if(typeof training.directional_rotation_augmentation==="boolean"){
  $("directional_rotation_augmentation").checked=training.directional_rotation_augmentation;
 }
 setTrainingButtonState(running);
 if(running){
  clearTimeout(trainingPollTimer);
  trainingPollTimer=setTimeout(refreshTrainingStatus,900);
 }
}
async function refreshTrainingStatus(){
 if(modelStatusBusy)return;
 modelStatusBusy=true;
 try{
  const result=await api("/api/train/status");
  updateTrainingPanel(result.training||{});
 }catch(error){
  $("model_message").textContent=error.message;
 }finally{modelStatusBusy=false;}
}
async function refreshTestStatus(){
 try{
  const result=await api("/api/test/status");
  const test=result.test||{};
  const button=$("test_mode");
  const trainingRunning=$("train_model").disabled;
  if(test.enabled!==testMode){
   testMode=!!test.enabled;
   $("selection_canvas").classList.toggle("test-mode",testMode);
   if(testMode){
    clearSelection();
    $("selection_canvas").classList.add("test-mode");
    clearTimeout(frameTimer);pollFrame();
   }else{
    $("selection_canvas").classList.remove("test-mode");
   }
  }
  button.disabled=(!test.available&&!testMode)||(trainingRunning&&!testMode);
  button.setAttribute("aria-pressed",testMode?"true":"false");
  button.textContent=testMode?"Stop Test Mode":(test.available?"Start Test Mode":(test.model_exists?"Model unavailable":"No saved model"));
  button.title=test.available
   ?"Run live detection with the saved "+String(test.model_type||"traffic-sign")+" model."
   :(test.model_load_error||("No compatible model found at "+String(test.model_path||"the runtime model path")+"; Test Mode is unavailable."));
  renderTestCandidateDiagnostics(test);
  if(testMode){
   const labels=(test.detections||[]).map(item=>item.label).filter(Boolean);
   $("test_summary").innerHTML="Test <b>"+Number(test.detection_count||0)+" accepted · "+
    Number(test.suppressed_count||0)+" inside ERROR · "+
    (test.hide_reject_error?"candidates hidden":Number(test.rejected_count||0)+" rejected")+"</b>";
   const gateStatus=test.rejection_enabled
    ?"Open-set rejection is active. "
    :"No valid rejector calibration is loaded; retrain the SVM. ";
   if(test.last_error)$("model_message").textContent="Test error: "+test.last_error;
   else $("model_message").textContent=gateStatus+(labels.length
    ?"Live detections: "+labels.join(", ")
    :"No accepted signs in the latest processed frame.");
  }else{
   $("test_summary").innerHTML="Test <b>off</b>";
  }
 }catch(error){
  $("test_mode").disabled=true;
 }
}
async function startTraining(){
 if(testMode)await stopTestMode();
 const button=$("train_model");button.disabled=true;button.textContent="Starting…";
 const directionalRotation=!!$("directional_rotation_augmentation").checked;
 $("directional_rotation_augmentation").disabled=true;
 try{
  const result=await post("/api/train",{
   directional_rotation_augmentation:directionalRotation
  });
  banner(result.message||"Training started.","info");
  updateTrainingPanel(result.training||{status:"running",message:result.message});
  await refreshTrainingStatus();
 }catch(error){
  banner(error.message,"error");
  await refreshTrainingStatus();
 }
}
async function startTestMode(){
 try{
  clearSelection();
  const result=await post("/api/test/start",{});
  testMode=true;
  $("selection_canvas").classList.add("test-mode");
  $("test_mode").textContent="Stop Test Mode";
  $("test_mode").setAttribute("aria-pressed","true");
  $("test_mode").disabled=false;
  $("test_summary").innerHTML="Test <b>starting…</b>";
  banner(result.message||"Live Test Mode started.","success");
  clearTimeout(frameTimer);pollFrame();
  await refreshTestStatus();
 }catch(error){banner(error.message,"error");await refreshTestStatus();}
}
async function stopTestMode(){
 try{
  await post("/api/test/stop",{});
 }catch(error){banner(error.message,"error");}
 testMode=false;
 $("test_mode").setAttribute("aria-pressed","false");
 $("selection_canvas").classList.remove("test-mode");
 $("test_summary").innerHTML="Test <b>off</b>";
 clearSelection();
 clearTimeout(frameTimer);pollFrame();
 await refreshTestStatus();
}
$("train_model").onclick=startTraining;
$("test_mode").onclick=()=>testMode?stopTestMode():startTestMode();
$("test_hide_reject_error").addEventListener("change",async event=>{
 const input=event.currentTarget;
 const desired=!!input.checked;
 input.disabled=true;
 try{
  const result=await post("/api/test/debug-options",{hide_reject_error:desired});
  input.checked=!!result.hide_reject_error;
  banner(input.checked
   ?"Rejected candidate overlays and rows are hidden; counts remain available."
   :"Rejected candidate overlays and rows are visible again.","success");
  await refreshTestStatus();
 }catch(error){
  input.checked=!desired;
  banner("Could not update Test Debug visibility: "+error.message,"error");
 }
 finally{input.disabled=false;}
});
$("test_candidate_list").addEventListener("click",async event=>{
 const button=event.target.closest("[data-save-negative]");
 if(!button||button.disabled)return;
 const sequence=Number(button.dataset.frameSequence);
 const candidateIndex=Number(button.dataset.saveNegative);
 button.disabled=true;button.textContent="Saving…";
 try{
  const result=await post("/api/test/save-negative",{
   frame_sequence:sequence,candidate_index:candidateIndex
  });
  button.textContent="Saved as ERROR";
  banner(result.message||"Hard negative saved.","success");
  await refreshGallery();
  await refreshTestStatus();
 }catch(error){
  button.disabled=false;button.textContent="Save as ERROR";
  banner(error.message,"error");
  await refreshTestStatus();
 }
});

async function refreshStatus(){
 try{
  const status=await api("/api/status");updateCameraState(status);
 }catch(error){$("camera_state").textContent="Workspace unavailable";}
 await Promise.all([refreshTrainingStatus(),refreshTestStatus()]);
}
document.addEventListener("keydown",event=>{
 if(event.key==="Escape"){closeDeleteReview();closeModal();clearSelection();resumeLiveStream();return;}
 const tag=(event.target&&event.target.tagName||"").toLowerCase();
 if(["input","textarea","select"].includes(tag))return;
 if((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==="a"&&event.target.closest&&event.target.closest(".gallery-panel")){event.preventDefault();selectAllFilteredSamples();return;}
 if(/^[0-5]$/.test(event.key)){chooseLabel(event.key);return;}
 if(event.key==="Enter"&&!$("save_sample").disabled){$("save_sample").click();}
});
window.addEventListener("resize",()=>{syncCanvasRect();drawSelection();});
document.addEventListener("visibilitychange",()=>{
 if(!document.hidden){syncCanvasRect();pollFrame();refreshStatus();refreshGallery();}
 else clearTimeout(frameTimer);
});
pollFrame();refreshStatus();refreshGallery();loadCollectorSettings();
setInterval(refreshStatus,1800);
</script>
</body>
</html>
"""
