-- MAIRA FlightTensioner — DCS World Telemetry Exporter
-- Safe ownship-only export (allow_ownship_export compatible for SP and MP servers).
-- Sends compact JSON over non-blocking UDP to 127.0.0.1:29765 at up to 100 Hz.
-- Safely chains onto any existing Export.lua hooks (SRS, Tacview, SimHub, SimShaker).

local FT = {}
FT.HOST = "127.0.0.1"
FT.PORT = 29765
FT.MIN_INTERVAL_SEC = 0.01 -- 100 Hz cap
FT.udp = nil
FT.last_send_wall = 0
FT.socket = nil

local function ft_safe_num(val, default)
    if type(val) == "number" and val == val and val ~= math.huge and val ~= -math.huge then
        return val
    end
    return default or 0
end

local function ft_escape_json(str)
    if type(str) ~= "string" then
        return ""
    end
    str = str:gsub("\\", "\\\\")
    str = str:gsub('"', '\\"')
    str = str:gsub("\n", " ")
    str = str:gsub("\r", " ")
    return str
end

local function ft_init_socket()
    local ok, sock = pcall(function()
        package.path = package.path .. ";.\\LuaSocket\\?.lua"
        package.cpath = package.cpath .. ";.\\LuaSocket\\?.dll"
        local s = require("socket")
        local u = s.udp()
        u:settimeout(0)
        u:setpeername(FT.HOST, FT.PORT)
        return { socket = s, udp = u }
    end)
    if ok and sock then
        FT.socket = sock.socket
        FT.udp = sock.udp
    end
end

local function ft_get_cockpit_arg(arg_id)
    local ok, val = pcall(function()
        local dev0 = GetDevice(0)
        if dev0 and dev0.get_argument_value then
            return dev0:get_argument_value(arg_id)
        end
        return nil
    end)
    if ok and type(val) == "number" then
        return val
    end
    return nil
end

local function ft_send_telemetry()
    if not FT.udp then
        return
    end

    -- Throttle by wall-clock time so we stay responsive even when DCS is paused
    if FT.socket and FT.socket.gettime then
        local now = FT.socket.gettime()
        if (now - FT.last_send_wall) < FT.MIN_INTERVAL_SEC then
            return
        end
        FT.last_send_wall = now
    end

    local ok_self, selfData = pcall(LoGetSelfData)
    if not ok_self or not selfData then
        return
    end

    local model = ft_escape_json(selfData.Name or "")
    local _, sim_time = pcall(LoGetModelTime)
    sim_time = ft_safe_num(sim_time, 0)

    local ax, ay, az = 0, 1.0, 0
    local ok_acc, acc = pcall(LoGetAccelerationUnits)
    if ok_acc and acc then
        ax = ft_safe_num(acc.x, 0)
        ay = ft_safe_num(acc.y, 1.0)
        az = ft_safe_num(acc.z, 0)
    end

    local RAD2DEG = 57.295779513
    local MS2KTS = 1.943844492

    local ok_aoa, aoa_rad = pcall(LoGetAngleOfAttack)
    local aoa_deg = ok_aoa and (ft_safe_num(aoa_rad, 0) * RAD2DEG) or 0

    local ok_ias, ias_ms = pcall(LoGetIndicatedAirSpeed)
    local ias_kts = ok_ias and (ft_safe_num(ias_ms, 0) * MS2KTS) or 0

    local ok_tas, tas_ms = pcall(LoGetTrueAirSpeed)
    local tas_kts = ok_tas and (ft_safe_num(tas_ms, 0) * MS2KTS) or 0

    local ok_vv, vv_ms = pcall(LoGetVerticalVelocity)
    vv_ms = ok_vv and ft_safe_num(vv_ms, 0) or 0

    local ok_agl, agl_m = pcall(LoGetAltitudeAboveGroundLevel)
    agl_m = ok_agl and ft_safe_num(agl_m, 0) or 0

    local pitch_deg = ft_safe_num(selfData.Pitch, 0) * RAD2DEG
    local bank_deg = ft_safe_num(selfData.Bank, 0) * RAD2DEG

    local wx, wy, wz = 0, 0, 0
    local ok_ang, ang = pcall(LoGetAngularVelocity)
    if ok_ang and ang then
        wx = ft_safe_num(ang.x, 0) * RAD2DEG
        wy = ft_safe_num(ang.y, 0) * RAD2DEG
        wz = ft_safe_num(ang.z, 0) * RAD2DEG
    end

    local ok_slip, slip = pcall(LoGetSlipBallPosition)
    slip = ok_slip and ft_safe_num(slip, 0) or 0

    -- Weight-on-wheels strut compression draw arguments (standard across DCS warbirds)
    local ok_wl, wow_l = pcall(LoGetAircraftDrawArgumentValue, 6)
    local ok_wr, wow_r = pcall(LoGetAircraftDrawArgumentValue, 4)
    local ok_wn, wow_n = pcall(LoGetAircraftDrawArgumentValue, 1)
    wow_l = ok_wl and ft_safe_num(wow_l, 0) or 0
    wow_r = ok_wr and ft_safe_num(wow_r, 0) or 0
    wow_n = ok_wn and ft_safe_num(wow_n, 0) or 0

    local gear, flaps, speedbrake = 0, 0, 0
    local ok_mech, mech = pcall(LoGetMechInfo)
    if ok_mech and mech then
        if mech.gear then gear = ft_safe_num(mech.gear.value or mech.gear.status, 0) end
        if mech.flaps then flaps = ft_safe_num(mech.flaps.value or mech.flaps.status, 0) end
        if mech.speedbrakes then speedbrake = ft_safe_num(mech.speedbrakes.value or mech.speedbrakes.status, 0) end
    end

    local rpm_pct = 0
    local ok_eng, eng = pcall(LoGetEngineInfo)
    if ok_eng and eng and eng.RPM then
        local rl = ft_safe_num(eng.RPM.left, 0)
        local rr = ft_safe_num(eng.RPM.right, 0)
        rpm_pct = math.max(rl, rr)
    end
    -- Fallback tachometer read for piston warbirds (P-51D/P-47D) if LoGetEngineInfo returns 0
    if rpm_pct <= 0.01 then
        local tach = ft_get_cockpit_arg(23)
        if tach and tach > 0 then
            rpm_pct = tach * 100.0
        end
    end

    -- Weapons: cannon/MG shells and external payload station counts
    local shells = -1
    local stations_count = -1
    local ok_pay, payload = pcall(LoGetPayloadInfo)
    if ok_pay and payload then
        if payload.Cannon and type(payload.Cannon.shells) == "number" then
            shells = payload.Cannon.shells
        end
        if type(payload.Stations) == "table" then
            local total = 0
            for _, st in pairs(payload.Stations) do
                if type(st) == "table" and type(st.count) == "number" then
                    total = total + st.count
                end
            end
            stations_count = total
        end
    end

    -- Secondary gunfire trigger indicator (works even with Unlimited Ammo on P-51D / P-47D)
    local gun_trigger = 0
    local m_lower = string.lower(model)
    if string.find(m_lower, "p%-51") or string.find(m_lower, "p%-47") then
        local ok_mf, mf = pcall(LoGetAircraftDrawArgumentValue, 432)
        if ok_mf and ft_safe_num(mf, 0) > 0.05 then
            gun_trigger = 1
        end
    end

    local json_msg = string.format(
        '{"model":"%s","t":%.4f,"ax":%.4f,"ay":%.4f,"az":%.4f,"aoa":%.3f,"ias":%.2f,"tas":%.2f,"vv":%.3f,"agl":%.2f,"pitch":%.2f,"bank":%.2f,"wx":%.2f,"wy":%.2f,"wz":%.2f,"slip":%.4f,"wow_l":%.3f,"wow_r":%.3f,"wow_n":%.3f,"gear":%.3f,"flaps":%.3f,"sb":%.3f,"rpm":%.2f,"shells":%d,"stations":%d,"gun_trig":%d}',
        model, sim_time, ax, ay, az, aoa_deg, ias_kts, tas_kts, vv_ms, agl_m,
        pitch_deg, bank_deg, wx, wy, wz, slip, wow_l, wow_r, wow_n,
        gear, flaps, speedbrake, rpm_pct, shells, stations_count, gun_trigger
    )

    pcall(function()
        FT.udp:send(json_msg)
    end)
end

-- Chain safely onto existing Export.lua callbacks
local prev_LuaExportStart = LuaExportStart
function LuaExportStart()
    ft_init_socket()
    if prev_LuaExportStart then
        pcall(prev_LuaExportStart)
    end
end

local prev_LuaExportAfterNextFrame = LuaExportAfterNextFrame
function LuaExportAfterNextFrame()
    pcall(ft_send_telemetry)
    if prev_LuaExportAfterNextFrame then
        pcall(prev_LuaExportAfterNextFrame)
    end
end

local prev_LuaExportStop = LuaExportStop
function LuaExportStop()
    if FT.udp then
        pcall(function() FT.udp:close() end)
        FT.udp = nil
    end
    if prev_LuaExportStop then
        pcall(prev_LuaExportStop)
    end
end
