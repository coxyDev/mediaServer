-- Exercise roomcast.qplug runtime logic with mocked Q-SYS APIs (lua5.4 tests/qplug_mock_test.lua)
local plug = arg[1] or "qsys/roomcast.qplug"

-- minimal JSON (enough for the test) -----------------------------------------
local json = { null = setmetatable({}, { __tostring = function() return "null" end }) }
function json.encode(t)
  local keys = {}
  for k in pairs(t) do keys[#keys + 1] = k end
  table.sort(keys)   -- deterministic for assertions
  local parts = {}
  for _, k in ipairs(keys) do parts[#parts + 1] = string.format('"%s":"%s"', k, tostring(t[k])) end
  return "{" .. table.concat(parts, ",") .. "}"
end
local decodeMap = {}
function json.decode(s) return decodeMap[s] end
package.preload["rapidjson"] = function() return json end

-- mock controls ----------------------------------------------------------------
local function newCtl(name)
  local c = { Name = name, String = "", Boolean = false, Value = 0, Choices = {}, triggered = 0 }
  function c:Trigger() self.triggered = self.triggered + 1 end
  return c
end

dofile(plug)
Properties = {}
for _, p in ipairs(GetProperties()) do Properties[p.Name] = { Value = p.Value } end
Properties["Room Count"].Value = 3
Properties["Debug"].Value = true

local props = {}
for k, v in pairs(Properties) do props[k] = v end
Controls = {}
for _, def in ipairs(GetControls(props)) do
  if def.Count == 1 then Controls[def.Name] = newCtl(def.Name)
  else
    Controls[def.Name] = {}
    for i = 1, def.Count do Controls[def.Name][i] = newCtl(def.Name .. " " .. i) end
  end
end
local layout = GetControlLayout(props)
assert(layout["Play 2"] and layout["Channel 3"] and layout["ChannelsURL"], "layout keys")

-- mock HttpClient: responses keyed by url -------------------------------------
local responses, calls = {}, {}
HttpClient = {}
local function respond(t)
  calls[#calls + 1] = (t.Method or "GET") .. " " .. t.Url .. " " .. (t.Data or "")
  local r = responses[(t.Method or "GET") .. " " .. t.Url] or { 0, nil }
  t.EventHandler(t, r[1], r[2], r[1] == 0 and "timeout" or nil, {})
end
HttpClient.Download = respond
HttpClient.Upload = respond
local timers = {}
Timer = { New = function() local t = {}; function t:Start(s) self.s = s; timers[#timers + 1] = self end; return t end }

-- fixtures
local CH = "CHANNELS"
decodeMap[CH] = { channels = {
  examclock = { name = "Exam Clock", type = "web", url = "http://x/" },
  hall = { name = "Main Hall", type = "stream", url = "rtsp://m/hall" },
} }
local IDLE = "IDLE"
decodeMap[IDLE] = { state = "idle", channel_name = json.null, retries = 0, output_actual = "off" }
local PLAYRESP = "PLAYRESP"
decodeMap[PLAYRESP] = { ok = true, status = { state = "connecting", channel_name = "Main Hall", retries = 0 } }

responses["GET http://chan/list.json"] = { 200, CH }
responses["GET http://10.0.0.1:8080/status"] = { 200, IDLE }
responses["POST http://10.0.0.1:8080/play"] = { 200, PLAYRESP }
responses["POST http://10.0.0.1:8080/stop"] = { 200, PLAYRESP }

Controls.ChannelsURL.String = "http://chan/list.json"
Controls.Token.String = "secret"
Controls.Host[1].String = "10.0.0.1"
Controls.Host[2].String = "10.0.0.2"   -- offline (no response)
Controls.RoomName[1].String = "B12"

-- mock projector components (Epson plugin instances), found by Code Name
local projectors = {}
local function newProj(name)
  projectors[name] = { InputHDMI = newCtl("InputHDMI"), Input = newCtl("Input"), PowerStatus = newCtl("PowerStatus") }
  projectors[name].PowerStatus.String = "On"
  return projectors[name]
end
newProj("Proj_B12"); newProj("Proj_C14"); newProj("Proj_M8")
Component = {
  New = function(name)
    local p = projectors[name]
    if not p then error("no component " .. name) end
    return setmetatable({}, { __index = function(_, k)
      local c = p[k]; if not c then error("no control " .. k) end; return c end })
  end,
  GetComponents = function()
    local t = { { Name = "Roomcast" }, { Name = "Bell_Scheduler" } }
    for n in pairs(projectors) do t[#t + 1] = { Name = n } end
    return t
  end,
}
Properties["Epson HDMI Input"].Value = "InputHDMI"
Properties["Epson Wireless Input"].Value = "Input=Screen Mirroring"
Properties["Epson Power Status"].Value = "PowerStatus"
Properties["Player Host Pattern"].Value = "rc-{room}.stmc.local"

-- run plugin runtime
dofile(plug)

assert(#Controls.Channel[1].Choices == 2 and Controls.Channel[1].Choices[1] == "Exam Clock", "choices")
assert(Controls.Online[1].Boolean == true and Controls.State[1].String == "Idle (output off)", "room1 idle")
assert(Controls.Online[2].Boolean == false and Controls.State[2].String == "Offline", "room2 offline")
assert(Controls.Status.Value == 1, "status compromised with one room offline: " .. Controls.Status.String)

-- play by display name
Controls.Channel[1].String = "Main Hall"
Controls.Play[1].EventHandler(Controls.Play[1])
assert(calls[#calls]:find('POST http://10.0.0.1:8080/play {"channel":"hall"}', 1, true), calls[#calls])
assert(Controls.SelectProjectorInput[1].triggered == 1, "projector input trigger fired")
assert(Controls.State[1].String == "Connecting: Main Hall", Controls.State[1].String)
assert(Controls.Active[1].Boolean == true, "active led")

-- raw id from a touch panel also works
Controls.Channel[1].String = "examclock"
Controls.Play[1].EventHandler(Controls.Play[1])
assert(calls[#calls]:find('"channel":"examclock"', 1, true), calls[#calls])

-- projector power off -> stop
local before = #calls
Controls.ProjectorPower[1].Boolean = false
Controls.ProjectorPower[1].EventHandler(Controls.ProjectorPower[1])
assert(calls[before + 1]:find("POST http://10.0.0.1:8080/stop", 1, true), "stop on projector off")

-- broadcast: only configured rooms; room 3 has no host
before = #calls
Controls.BroadcastChannel.String = "Exam Clock"
Controls.BroadcastAll.EventHandler(Controls.BroadcastAll)
local n = 0
for k = before + 1, #calls do if calls[k]:find("/play", 1, true) then n = n + 1 end end
assert(n == 2, "broadcast to 2 configured rooms, got " .. n)

-- empty channel
Controls.Channel[3].String = ""
Controls.Host[3].String = "10.0.0.3"
Controls.Play[3].EventHandler(Controls.Play[3])
assert(Controls.State[3].String == "Select a channel first")

-- ChannelList published for panels, sorted by display name
assert(Controls.ChannelList.String ==
  '[{"id":"examclock","name":"Exam Clock"},{"id":"hall","name":"Main Hall"}]', Controls.ChannelList.String)

-- panel Source: channel by id -> play + HDMI trigger + CurrentSource
local trig = Controls.SelectProjectorInput[1].triggered
Controls.Source[1].String = "hall"
Controls.Source[1].EventHandler(Controls.Source[1])
assert(calls[#calls]:find('"channel":"hall"', 1, true), calls[#calls])
assert(Controls.Source[1].String == "", "source re-armed")
assert(Controls.SelectProjectorInput[1].triggered == trig + 1, "hdmi input for channel")
assert(Controls.CurrentSource[1].String == "hall", "current=" .. Controls.CurrentSource[1].String)

-- panel Source: wireless -> stop + wireless trigger
Controls.Source[1].String = "wireless"
Controls.Source[1].EventHandler(Controls.Source[1])
assert(calls[#calls]:find("/stop", 1, true), calls[#calls])
assert(Controls.SelectWirelessInput[1].triggered == 1, "wireless trigger")
assert(Controls.CurrentSource[1].String == "wireless", "current wireless")

-- idle poll must NOT wipe a local source (hdmi/wireless)
Controls.Host[1].EventHandler(Controls.Host[1])
assert(Controls.CurrentSource[1].String == "wireless", "wireless kept on idle poll")

-- panel Source: hdmi (same choice twice still fires because Source re-arms)
for _ = 1, 2 do
  Controls.Source[1].String = "HDMI"
  Controls.Source[1].EventHandler(Controls.Source[1])
end
assert(Controls.SelectProjectorInput[1].triggered == trig + 3, "hdmi trigger twice")
assert(Controls.CurrentSource[1].String == "hdmi")

-- a channel name from the panel works too
Controls.Source[1].String = "Exam Clock"
Controls.Source[1].EventHandler(Controls.Source[1])
assert(calls[#calls]:find('"channel":"examclock"', 1, true), calls[#calls])

-- channel stopped elsewhere -> idle poll clears CurrentSource
Controls.CurrentSource[1].String = "examclock"
Controls.Host[1].EventHandler(Controls.Host[1])
assert(Controls.CurrentSource[1].String == "", "cleared after idle poll")

-- projector power off clears CurrentSource
Controls.CurrentSource[1].String = "hdmi"
Controls.ProjectorPower[1].Boolean = false
Controls.ProjectorPower[1].EventHandler(Controls.ProjectorPower[1])
assert(Controls.CurrentSource[1].String == "", "cleared on projector off")

-------------------------------------------------------------------- v0.3: projectors by Code Name
-- HDMI input button on Proj_B12 was triggered by the channel/hdmi selections above
assert(projectors["Proj_B12"].InputHDMI.triggered >= 3, "epson HDMI trigger " .. projectors["Proj_B12"].InputHDMI.triggered)
-- wireless spec "Input=Screen Mirroring" sets a string control
Controls.Source[1].String = "wireless"
Controls.Source[1].EventHandler(Controls.Source[1])
assert(projectors["Proj_B12"].Input.String == "Screen Mirroring", "epson wireless string")

-- Epson power status: warming up -> no stop; standby -> stop + clear
Controls.CurrentSource[1].String = "examclock"
local pc = projectors["Proj_B12"].PowerStatus
before = #calls
pc.String = "Warming Up"; pc.EventHandler(pc)
assert(#calls == before, "no stop while warming up")
pc.String = "Standby"; pc.EventHandler(pc)
assert(calls[before + 1]:find("POST http://10.0.0.1:8080/stop", 1, true), "stop on epson standby")
assert(Controls.CurrentSource[1].String == "", "cleared on epson standby")
pc.String = "Standby"; before = #calls; pc.EventHandler(pc)
assert(#calls == before, "no repeat stop while already off")

-- host pattern: room with a name but no Host uses rc-{room}.stmc.local
Controls.Host[3].String = ""
Controls.RoomName[3].String = "C14"
Controls.RoomName[3].EventHandler(Controls.RoomName[3])
assert(calls[#calls]:find("GET http://rc-c14.stmc.local:8080/status", 1, true), calls[#calls])

-- discovery fills empty rows (room 2 has no name yet) with remaining Proj_* rooms, sorted
Controls.RoomName[3].String = ""
Controls.DiscoverRooms.EventHandler(Controls.DiscoverRooms)
assert(Controls.RoomName[2].String == "C14" and Controls.RoomName[3].String == "M8",
  Controls.RoomName[2].String .. "/" .. Controls.RoomName[3].String)
assert(Controls.RoomName[1].String == "B12", "existing row untouched")
assert(Controls.Status.String:find("Discovered 2", 1, true), Controls.Status.String)

-- missing projector component -> no crash, room still works
Controls.RoomName[1].String = "NOPE"
Controls.RoomName[1].EventHandler(Controls.RoomName[1])
Controls.Source[1].String = "hdmi"
Controls.Source[1].EventHandler(Controls.Source[1])

-- timers created
assert(#timers == 2 and timers[1].s > 0, "timers")
print("qplug mock test: all assertions passed")
