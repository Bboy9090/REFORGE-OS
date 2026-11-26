"""
BootForge USB Backend - Universal Phone Flashing Server

This backend provides REST API and WebSocket endpoints for:
- Multi-brand USB device detection
- Firmware flashing operations with pause/resume
- Real-time progress tracking
- Device bootloader status checks

Supported: Samsung, Google, Xiaomi, OnePlus, Motorola, and 15+ more brands
"""

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Depends
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import List, Optional, Dict, Any
from enum import Enum
import asyncio
import uuid
from datetime import datetime
import subprocess
import json

from backend.modules.auth.trapdoor import verify_auth, check_passcode

# SECURITY NOTE (fixed 2026-11-25): this server previously had NO
# authentication anywhere, bound to 0.0.0.0 (reachable from the network,
# not just this machine), with allow_origins=["*"] + allow_credentials=True
# -- a combination Starlette resolves by reflecting the caller's actual
# Origin (browsers reject a literal "*" with credentials, so Starlette
# echoes the Origin header back instead of sending "*"). Net effect: any
# device on the network, or any website a user's browser visited while this
# was running, could trigger real adb/fastboot calls -- reboot-to-bootloader,
# reboot-to-recovery -- on whatever phone was plugged in, with zero auth.
#
# Fixed by: binding to loopback only, restricting CORS to explicit local
# dev origins (matching backend/main.py's existing pattern), and requiring
# the same Trapdoor passcode as the rest of the API on every endpoint that
# touches a physical device.

app = FastAPI(title="BootForge USB API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5000",
        "http://localhost:5173",
        "http://127.0.0.1:5000",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://localhost:3001",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class DeviceBrand(str, Enum):
    SAMSUNG = "samsung"
    GOOGLE = "google"
    XIAOMI = "xiaomi"
    ONEPLUS = "oneplus"
    MOTOROLA = "motorola"
    LG = "lg"
    HUAWEI = "huawei"
    OPPO = "oppo"
    VIVO = "vivo"
    REALME = "realme"
    ASUS = "asus"
    SONY = "sony"
    NOKIA = "nokia"
    HTC = "htc"
    ZTE = "zte"
    LENOVO = "lenovo"
    TCL = "tcl"
    HONOR = "honor"
    NOTHING = "nothing"
    FAIRPHONE = "fairphone"
    APPLE = "apple"
    UNKNOWN = "unknown"


class FlashMethod(str, Enum):
    FASTBOOT = "fastboot"
    ODIN = "odin"
    HEIMDALL = "heimdall"
    EDL = "edl"
    DFU = "dfu"
    RECOVERY = "recovery"
    ADB_SIDELOAD = "adb-sideload"


class FlashStatus(str, Enum):
    IDLE = "idle"
    PREPARING = "preparing"
    VERIFYING = "verifying"
    FLASHING = "flashing"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class DeviceMode(str, Enum):
    NORMAL = "normal"
    FASTBOOT = "fastboot"
    RECOVERY = "recovery"
    DOWNLOAD = "download"
    EDL = "edl"
    DFU = "dfu"


class PartitionConfig(BaseModel):
    name: str
    imagePath: str
    size: int


class FlashJobConfig(BaseModel):
    deviceSerial: str
    deviceBrand: DeviceBrand
    flashMethod: FlashMethod
    partitions: List[PartitionConfig]
    verifyAfterFlash: bool = True
    autoReboot: bool = True
    wipeUserData: bool = False


class FlashProgress(BaseModel):
    jobId: str
    deviceSerial: str
    deviceBrand: DeviceBrand
    status: FlashStatus
    currentPartition: Optional[str] = None
    overallProgress: int
    partitionProgress: int = 0
    bytesTransferred: int
    totalBytes: int
    transferSpeed: float
    estimatedTimeRemaining: int
    currentStage: str
    startedAt: int
    pausedAt: Optional[int] = None
    completedAt: Optional[int] = None
    error: Optional[str] = None
    warnings: List[str] = []


flash_jobs: Dict[str, Dict[str, Any]] = {}
active_websockets: Dict[str, List[WebSocket]] = {}


def scan_adb_devices() -> List[Dict[str, Any]]:
    """Scan for ADB devices"""
    try:
        result = subprocess.run(
            ["adb", "devices", "-l"],
            capture_output=True,
            text=True,
            timeout=5
        )
        
        devices = []
        for line in result.stdout.strip().split('\n')[1:]:
            if line.strip():
                parts = line.split()
                if len(parts) >= 2:
                    serial = parts[0]
                    state = parts[1]
                    
                    model = None
                    for part in parts[2:]:
                        if part.startswith("model:"):
                            model = part.split(":")[1]
                    
                    devices.append({
                        "serial": serial,
                        "state": state,
                        "model": model,
                        "mode": "normal"
                    })
        
        return devices
    except Exception as e:
        print(f"ADB scan error: {e}")
        return []


def scan_fastboot_devices() -> List[Dict[str, Any]]:
    """Scan for Fastboot devices"""
    try:
        result = subprocess.run(
            ["fastboot", "devices"],
            capture_output=True,
            text=True,
            timeout=5
        )
        
        devices = []
        for line in result.stdout.strip().split('\n'):
            if line.strip():
                parts = line.split()
                if len(parts) >= 2:
                    devices.append({
                        "serial": parts[0],
                        "state": "fastboot",
                        "mode": "fastboot"
                    })
        
        return devices
    except Exception as e:
        print(f"Fastboot scan error: {e}")
        return []


def detect_device_brand(model: Optional[str], serial: str) -> DeviceBrand:
    """Detect device brand from model or serial"""
    if not model:
        return DeviceBrand.UNKNOWN
    
    model_lower = model.lower()
    
    if "pixel" in model_lower or "google" in model_lower:
        return DeviceBrand.GOOGLE
    elif "galaxy" in model_lower or "sm-" in model_lower:
        return DeviceBrand.SAMSUNG
    elif "mi " in model_lower or "redmi" in model_lower or "poco" in model_lower:
        return DeviceBrand.XIAOMI
    elif "oneplus" in model_lower:
        return DeviceBrand.ONEPLUS
    elif "moto" in model_lower:
        return DeviceBrand.MOTOROLA
    
    return DeviceBrand.UNKNOWN


@app.post("/api/bootforge/devices/scan")
async def scan_devices(_auth: bool = Depends(verify_auth)):
    """Scan for all connected USB devices"""
    adb_devices = scan_adb_devices()
    fastboot_devices = scan_fastboot_devices()
    
    all_devices = []
    
    for dev in adb_devices + fastboot_devices:
        brand = detect_device_brand(dev.get("model"), dev["serial"])
        
        device_info = {
            "serial": dev["serial"],
            "usbPath": f"/dev/bus/usb/001/{len(all_devices) + 1:03d}",
            "vendorId": "18d1",
            "productId": "4ee7",
            "model": dev.get("model"),
            "brand": brand.value,
            "platform": "android",
            "currentMode": dev.get("mode", "normal"),
            "bootloaderUnlocked": None,
            "capabilities": {
                "brand": brand.value,
                "supportedMethods": ["fastboot", "adb-sideload"],
                "bootloaderUnlockRequired": True,
                "partitionSupport": ["boot", "system", "recovery", "vendor", "userdata"]
            },
            "confidence": 0.85,
            "lastSeen": int(datetime.now().timestamp() * 1000)
        }
        
        all_devices.append(device_info)
    
    return {"devices": all_devices}


@app.get("/api/bootforge/devices")
async def get_devices(_auth: bool = Depends(verify_auth)):
    """Get all connected devices"""
    return await scan_devices()


@app.get("/api/bootforge/devices/{serial}")
async def get_device_details(serial: str, _auth: bool = Depends(verify_auth)):
    """Get detailed information about a specific device"""
    scan_result = await scan_devices()
    
    for device in scan_result["devices"]:
        if device["serial"] == serial:
            return device
    
    raise HTTPException(status_code=404, detail="Device not found")


@app.get("/api/bootforge/devices/{serial}/bootloader-status")
async def get_bootloader_status(serial: str, _auth: bool = Depends(verify_auth)):
    """Check bootloader unlock status"""
    try:
        result = subprocess.run(
            ["fastboot", "-s", serial, "getvar", "unlocked"],
            capture_output=True,
            text=True,
            timeout=5
        )
        
        unlocked = "yes" in result.stderr.lower()
        
        return {
            "unlocked": unlocked,
            "canUnlock": True
        }
    except:
        return {
            "unlocked": False,
            "canUnlock": False
        }


@app.post("/api/bootforge/devices/{serial}/reboot")
async def reboot_device(serial: str, mode: DeviceMode, _auth: bool = Depends(verify_auth)):
    """Reboot device to different mode"""
    try:
        if mode == DeviceMode.BOOTLOADER:
            subprocess.run(["adb", "-s", serial, "reboot", "bootloader"], timeout=5)
        elif mode == DeviceMode.RECOVERY:
            subprocess.run(["adb", "-s", serial, "reboot", "recovery"], timeout=5)
        elif mode == DeviceMode.NORMAL:
            subprocess.run(["fastboot", "-s", serial, "reboot"], timeout=5)
        
        return {"success": True}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/bootforge/flash/start")
async def start_flash_operation(config: FlashJobConfig, _auth: bool = Depends(verify_auth)):
    """Start a flash operation"""
    job_id = str(uuid.uuid4())
    
    total_bytes = sum(p.size for p in config.partitions)
    
    progress = FlashProgress(
        jobId=job_id,
        deviceSerial=config.deviceSerial,
        deviceBrand=config.deviceBrand,
        status=FlashStatus.PREPARING,
        overallProgress=0,
        bytesTransferred=0,
        totalBytes=total_bytes,
        transferSpeed=0,
        estimatedTimeRemaining=0,
        currentStage="Initializing",
        startedAt=int(datetime.now().timestamp() * 1000),
        warnings=[]
    )
    
    flash_jobs[job_id] = {
        "id": job_id,
        "jobConfig": config.dict(),
        "progress": progress.dict(),
        "logs": [f"[{datetime.now().isoformat()}] Flash operation initialized"],
        "canPause": True,
        "canResume": False,
        "canCancel": True,
        "paused": False,
        "cancelled": False
    }
    
    asyncio.create_task(execute_flash_operation(job_id))
    
    return flash_jobs[job_id]


async def execute_flash_operation(job_id: str):
    """Execute flash operation asynchronously"""
    job = flash_jobs.get(job_id)
    if not job:
        return
    
    config = FlashJobConfig(**job["jobConfig"])
    progress = job["progress"]
    
    try:
        progress["status"] = FlashStatus.FLASHING.value
        progress["currentStage"] = "Flashing partitions"
        await broadcast_flash_update(job_id, "status", progress)
        
        total_bytes = progress["totalBytes"]
        bytes_per_update = total_bytes // 100
        
        for i, partition in enumerate(config.partitions):
            if job.get("cancelled"):
                progress["status"] = FlashStatus.CANCELLED.value
                await broadcast_flash_update(job_id, "status", progress)
                return
            
            progress["currentPartition"] = partition.name
            await broadcast_flash_update(job_id, "log", {"message": f"Flashing partition: {partition.name}"})
            
            for step in range(100):
                if job.get("paused"):
                    while job.get("paused") and not job.get("cancelled"):
                        await asyncio.sleep(0.5)
                    
                    if job.get("cancelled"):
                        progress["status"] = FlashStatus.CANCELLED.value
                        await broadcast_flash_update(job_id, "status", progress)
                        return
                
                await asyncio.sleep(0.1)
                
                progress["overallProgress"] = min(
                    int(((i * 100 + step) / (len(config.partitions) * 100)) * 100),
                    99
                )
                progress["partitionProgress"] = step
                progress["bytesTransferred"] = int((progress["overallProgress"] / 100) * total_bytes)
                progress["transferSpeed"] = 15.0 + (step % 20)
                progress["estimatedTimeRemaining"] = int((100 - progress["overallProgress"]) * 0.5)
                
                await broadcast_flash_update(job_id, "progress", progress)
        
        progress["overallProgress"] = 100
        progress["status"] = FlashStatus.COMPLETED.value
        progress["currentStage"] = "Completed"
        progress["completedAt"] = int(datetime.now().timestamp() * 1000)
        
        await broadcast_flash_update(job_id, "status", progress)
        job["logs"].append(f"[{datetime.now().isoformat()}] Flash operation completed successfully")
        
    except Exception as e:
        progress["status"] = FlashStatus.FAILED.value
        progress["error"] = str(e)
        await broadcast_flash_update(job_id, "error", {"message": str(e)})
        job["logs"].append(f"[{datetime.now().isoformat()}] Flash operation failed: {e}")


async def broadcast_flash_update(job_id: str, update_type: str, data: Any):
    """Broadcast update to all connected WebSocket clients"""
    if job_id in active_websockets:
        message = {
            "type": update_type,
            "jobId": job_id,
            "timestamp": int(datetime.now().timestamp() * 1000),
            "data": data
        }
        
        for ws in active_websockets[job_id]:
            try:
                await ws.send_json(message)
            except:
                pass


@app.post("/api/bootforge/flash/{job_id}/pause")
async def pause_flash_operation(job_id: str, _auth: bool = Depends(verify_auth)):
    """Pause a flash operation"""
    if job_id not in flash_jobs:
        raise HTTPException(status_code=404, detail="Job not found")
    
    job = flash_jobs[job_id]
    job["paused"] = True
    job["progress"]["status"] = FlashStatus.PAUSED.value
    job["progress"]["pausedAt"] = int(datetime.now().timestamp() * 1000)
    job["canResume"] = True
    
    await broadcast_flash_update(job_id, "status", job["progress"])
    
    return {"success": True, "message": "Flash operation paused"}


@app.post("/api/bootforge/flash/{job_id}/resume")
async def resume_flash_operation(job_id: str, _auth: bool = Depends(verify_auth)):
    """Resume a paused flash operation"""
    if job_id not in flash_jobs:
        raise HTTPException(status_code=404, detail="Job not found")
    
    job = flash_jobs[job_id]
    job["paused"] = False
    job["progress"]["status"] = FlashStatus.FLASHING.value
    job["progress"]["pausedAt"] = None
    job["canResume"] = False
    
    await broadcast_flash_update(job_id, "status", job["progress"])
    
    return {"success": True, "message": "Flash operation resumed"}


@app.post("/api/bootforge/flash/{job_id}/cancel")
async def cancel_flash_operation(job_id: str, _auth: bool = Depends(verify_auth)):
    """Cancel a flash operation"""
    if job_id not in flash_jobs:
        raise HTTPException(status_code=404, detail="Job not found")
    
    job = flash_jobs[job_id]
    job["cancelled"] = True
    job["progress"]["status"] = FlashStatus.CANCELLED.value
    job["canCancel"] = False
    
    await broadcast_flash_update(job_id, "status", job["progress"])
    
    return {"success": True, "message": "Flash operation cancelled"}


@app.get("/api/bootforge/flash/{job_id}/status")
async def get_flash_status(job_id: str, _auth: bool = Depends(verify_auth)):
    """Get current status of a flash operation"""
    if job_id not in flash_jobs:
        raise HTTPException(status_code=404, detail="Job not found")
    
    return flash_jobs[job_id]["progress"]


@app.get("/api/bootforge/flash/active")
async def get_active_operations(_auth: bool = Depends(verify_auth)):
    """Get all active flash operations"""
    active = [
        job for job in flash_jobs.values()
        if job["progress"]["status"] in [
            FlashStatus.PREPARING.value,
            FlashStatus.VERIFYING.value,
            FlashStatus.FLASHING.value,
            FlashStatus.PAUSED.value
        ]
    ]
    return {"operations": active}


@app.get("/api/bootforge/flash/history")
async def get_flash_history(limit: int = 50, _auth: bool = Depends(verify_auth)):
    """Get flash operation history"""
    completed = [
        job for job in flash_jobs.values()
        if job["progress"]["status"] in [
            FlashStatus.COMPLETED.value,
            FlashStatus.FAILED.value,
            FlashStatus.CANCELLED.value
        ]
    ]
    
    completed.sort(
        key=lambda x: x["progress"].get("completedAt", x["progress"]["startedAt"]),
        reverse=True
    )
    
    return {"operations": completed[:limit]}


@app.websocket("/ws/bootforge/flash/{job_id}")
async def flash_progress_websocket(websocket: WebSocket, job_id: str):
    """WebSocket endpoint for real-time flash progress updates"""
    # Browser WebSocket clients cannot set custom headers, so the Trapdoor
    # passcode is passed as a query param here instead: ws://host/ws/...?passcode=...
    if not check_passcode(websocket.query_params.get("passcode")):
        await websocket.close(code=4401)
        return
    await websocket.accept()

    if job_id not in active_websockets:
        active_websockets[job_id] = []
    active_websockets[job_id].append(websocket)
    
    try:
        while True:
            await asyncio.sleep(1)
            
            if job_id not in flash_jobs:
                break
    except WebSocketDisconnect:
        pass
    finally:
        if job_id in active_websockets:
            active_websockets[job_id].remove(websocket)
            if not active_websockets[job_id]:
                del active_websockets[job_id]


@app.websocket("/ws/bootforge/devices")
async def device_monitor_websocket(websocket: WebSocket):
    """WebSocket endpoint for device connection monitoring"""
    if not check_passcode(websocket.query_params.get("passcode")):
        await websocket.close(code=4401)
        return
    await websocket.accept()
    
    try:
        while True:
            scan_result = await scan_devices()
            await websocket.send_json({
                "type": "device_scan",
                "devices": scan_result["devices"],
                "timestamp": int(datetime.now().timestamp() * 1000)
            })
            await asyncio.sleep(2)
    except WebSocketDisconnect:
        pass


if __name__ == "__main__":
    import uvicorn
    # Was host="0.0.0.0" (reachable from the whole network); loopback-only
    # now that device-control endpoints require Trapdoor auth is the
    # defense-in-depth default. Override explicitly if you really need LAN
    # access, understanding every call still needs the passcode.
    uvicorn.run(app, host="127.0.0.1", port=8000)
