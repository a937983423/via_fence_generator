#!/usr/bin/env python

# Implementation of the action plugin derived from pcbnew.ActionPlugin
import pcbnew
import os
import sys
import re
import time
import json
import math
import wx
import configparser

from collections import OrderedDict
from .viafence import *
from .viafence_dialogs import *

debug = False
temporary_fix = False


def wxLogDebug(msg, show):
    """printing messages only if show is omitted or True"""
    if show:
        wx.LogMessage(msg)


def getTrackAngleRadians(track):
    return math.atan2(
        (track.GetEnd().y - track.GetStart().y), (track.GetEnd().x - track.GetStart().x)
    )


def distance(p1, p2):
    return math.hypot(p1.y - p2.y, p1.x - p2.x)


class ViaFenceAction(pcbnew.ActionPlugin):
    def defaults(self):
        self.name = "过孔围栏生成器\n版本 3.2"
        self.category = "修改PCB"
        self.description = "为网络或走线添加过孔围栏"
        self.icon_file_name = os.path.join(
            os.path.dirname(__file__), "resources/via2side.png"
        )
        self.show_toolbar_button = True

    def dumpJSON(self, file):
        dict = {
            "pathList": getattr(self, "finalPathList", []),
            "viaOffset": self.viaOffset,
            "viaPitch": self.viaPitch,
            "viaPoints": self.viaPoints if hasattr(self, "viaPoints") else [],
        }
        with open(file, "w") as file:
            json.dump(dict, file, indent=4, sort_keys=True)

    def getLayerMap(self):
        layerMap = []
        for i in list(range(pcbnew.PCB_LAYER_ID_COUNT)):
            if self.boardObj.IsLayerEnabled(i):
                layerMap += [[i, self.boardObj.GetLayerName(i)]]
        return OrderedDict(layerMap)

    def getNetMap(self):
        netMap = OrderedDict(self.boardObj.GetNetsByNetcode())
        netMap.pop(0)
        return netMap

    def createNetFilterSuggestions(self):
        netFilterList = ["*"]
        netList = [self.netMap[item].GetNetname() for item in self.netMap]
        diffMap = {"+": "-", "P": "N", "-": "+", "N": "P"}
        regexMap = {"+": "[+-]", "-": "[+-]", "P": "[PN]", "N": "[PN]"}
        invertDiffNet = lambda netName: netName[0:-1] + diffMap[netName[-1]]
        isDiffNet = lambda netName: True if netName[-1] in diffMap.keys() else False

        for netName in netList:
            if isDiffNet(netName) and invertDiffNet(netName) in netList:
                filterText = netName[0:-1] + regexMap[netName[-1]]
                if filterText not in netFilterList:
                    netFilterList += [filterText]

            netFilterList += [netName]

        return netFilterList

    def regExFromSimpleEx(self, simpleEx):
        subsTable = {r"\[": "[", r"\]": "]", r"\*": ".*"}
        regEx = re.escape(simpleEx)
        for subsFrom, subsTo in subsTable.items():
            regEx = regEx.replace(subsFrom, subsTo)
        return regEx

    def get_copper_layers(self):
        """获取所有铜层ID列表"""
        copper_layers = []
        for i in range(pcbnew.PCB_LAYER_ID_COUNT):
            layer_name = self.boardObj.GetLayerName(i)
            if "Cu" in layer_name and self.boardObj.IsLayerEnabled(i):
                copper_layers.append(i)
        return sorted(copper_layers)

    def createVias(self, viaPoints, viaDrill, viaSize, netCode, layerId=0):
        """创建过孔，支持多层板
        layerId: 用户选择的层ID
        如果选择了中间层，过孔连接到该层和底层
        """
        newVias = []

        # 获取所有铜层
        copper_layers = self.get_copper_layers()

        # 确定起始层和结束层
        if not copper_layers:
            # 没有铜层，使用默认值
            start_layer = pcbnew.F_Cu
            end_layer = pcbnew.B_Cu
        elif layerId == copper_layers[0]:
            # 用户选择了顶层铜层，使用传统的顶层到底层
            start_layer = pcbnew.F_Cu
            end_layer = pcbnew.B_Cu
        elif layerId == copper_layers[-1]:
            # 用户选择了底层铜层
            start_layer = pcbnew.B_Cu
            end_layer = pcbnew.F_Cu
        elif layerId in copper_layers:
            # 用户选择了中间层，过孔连接该层到底层
            start_layer = layerId
            end_layer = pcbnew.B_Cu
        else:
            # 默认值
            start_layer = pcbnew.F_Cu
            end_layer = pcbnew.B_Cu

        for viaPoint in viaPoints:
            newVia = pcbnew.PCB_VIA(self.boardObj)
            self.boardObj.Add(newVia)

            newVia.SetPosition(pcbnew.VECTOR2I(int(viaPoint[0]), int(viaPoint[1])))
            newVia.SetWidth(int(viaSize))
            newVia.SetDrill(int(viaDrill))
            # KiCad 10 compatibility: SetViaType with fallback
            via_type = getattr(
                pcbnew, "VIA_THROUGH", getattr(pcbnew, "VIATYPE_THROUGH", 0)
            )
            try:
                newVia.SetViaType(via_type)
            except Exception:
                # If SetViaType fails, try with integer 0 (through-hole)
                try:
                    newVia.SetViaType(0)
                except Exception:
                    pass  # KiCad will use default type
            newVia.SetLayerPair(start_layer, end_layer)
            net_obj = self.boardObj.FindNet(netCode)
            if net_obj:
                newVia.SetNet(net_obj)

            newVias += [newVia]

        return newVias

    def onDeleteClick(self, event):
        return self.mainDlg.EndModal(wx.ID_DELETE)

    def checkPads(self):
        if not (hasattr(pcbnew, "DRAWSEGMENT")) and temporary_fix:
            self.clearance = 0
        else:
            self.clearance = (
                self.boardObj.GetDesignSettings().GetDefault().GetClearance()
            )
        l_clearance = self.clearance + self.viaSize
        viasToRemove = []
        removed = False
        expansion = 1.6

        # 获取过孔的起始层和结束层
        copper_layers = self.get_copper_layers()
        if not copper_layers:
            target_layers = [pcbnew.F_Cu, pcbnew.B_Cu]
        elif self.layerId == copper_layers[0]:
            target_layers = [pcbnew.F_Cu, pcbnew.B_Cu]
        elif self.layerId == copper_layers[-1]:
            target_layers = [pcbnew.B_Cu, pcbnew.F_Cu]
        elif self.layerId in copper_layers:
            target_layers = [self.layerId, pcbnew.B_Cu]
        else:
            target_layers = [pcbnew.F_Cu, pcbnew.B_Cu]

        for pad in self.boardObj.GetPads():
            # 只检查与目标层重叠的焊盘
            pad_layers = pad.GetLayerSet()
            pad_on_target_layer = False
            for target_layer in target_layers:
                if pad_layers.TestLayer(target_layer):
                    pad_on_target_layer = True
                    break
            if not pad_on_target_layer:
                continue

            if not (hasattr(pcbnew, "DRAWSEGMENT")) and temporary_fix:
                pad_clr = 0
                local_offset = max(pad_clr, self.clearance) + (self.viaSize / 2)
            else:
                local_offset = max(pad.GetClearance(), self.clearance) + (
                    self.viaSize / 2
                )
            max_size = max(pad.GetSize().x, pad.GetSize().y)

            for viaPos in self.viaPointsSafe:
                start_rect = pcbnew.wxPoint(
                    viaPos[0] - local_offset * expansion,
                    viaPos[1] - local_offset * expansion,
                )
                size_rect = pcbnew.wxSize(
                    2 * expansion * local_offset, 2 * expansion * local_offset
                )
                wxLogDebug(
                    str(pcbnew.ToMM(start_rect)) + "::" + str(pcbnew.ToMM(size_rect)),
                    debug,
                )
                if hasattr(pcbnew, "EDA_RECT"):
                    hTest = pcbnew.EDA_RECT(start_rect, size_rect)
                elif hasattr(pcbnew, "wxPoint()"):
                    hTest = pcbnew.BOX2I(
                        pcbnew.VECTOR2I(int(start_rect.x), int(start_rect.y)),
                        pcbnew.VECTOR2I(int(size_rect.x), int(size_rect.y)),
                    )
                else:
                    hTest = pcbnew.BOX2I(
                        pcbnew.VECTOR2I(
                            int(viaPos[0] - local_offset * expansion),
                            int(viaPos[1] - local_offset * expansion),
                        ),
                        pcbnew.VECTOR2I(
                            int(2 * expansion * local_offset),
                            int(2 * expansion * local_offset),
                        ),
                    )
                if pad.HitTest(hTest, False):
                    wxLogDebug("Hit on Pad: viaPos:" + str(viaPos), debug)
                    viasToRemove.append(viaPos)
                    removed = True

        newPoints = [p for p in self.viaPointsSafe if p not in viasToRemove]
        self.viaPointsSafe = newPoints
        return removed

    def checkTracks(self):
        if not (hasattr(pcbnew, "DRAWSEGMENT")) and temporary_fix:
            self.clearance = 0
        else:
            self.clearance = (
                self.boardObj.GetDesignSettings().GetDefault().GetClearance()
            )
        l_clearance = self.clearance + self.viaSize
        viasToRemove = []
        removed = False
        expansion = 2
        copper_layers = self.get_copper_layers()
        if not copper_layers:
            target_layers = [pcbnew.F_Cu, pcbnew.B_Cu]
        elif self.layerId == copper_layers[0]:
            target_layers = [pcbnew.F_Cu, pcbnew.B_Cu]
        elif self.layerId == copper_layers[-1]:
            target_layers = [pcbnew.B_Cu, pcbnew.F_Cu]
        elif self.layerId in copper_layers:
            target_layers = [self.layerId, pcbnew.B_Cu]
        else:
            target_layers = [pcbnew.F_Cu, pcbnew.B_Cu]

        for track in self.boardObj.GetTracks():
            # 只检查与目标层重叠的走线
            if hasattr(track, "IsOnLayer"):
                track_on_target_layer = False
                for target_layer in target_layers:
                    if track.IsOnLayer(target_layer):
                        track_on_target_layer = True
                        break
                if not track_on_target_layer:
                    continue
            elif hasattr(track, "GetLayer"):
                if track.GetLayer() not in target_layers:
                    continue

            if not (hasattr(pcbnew, "DRAWSEGMENT")) and temporary_fix:
                trk_clr = 0
                local_offset = max(trk_clr, self.clearance) + (self.viaSize / 2)
            else:
                local_offset = max(track.GetClearance(), self.clearance) + (
                    self.viaSize / 2
                )
            angle = abs(math.degrees(getTrackAngleRadians(track)))
            if (
                (angle > 15 and angle < 75)
                or (angle > 105 and angle < 165)
                or (angle > 195 and angle < 255)
                or (angle > 285 and angle < 345)
            ):
                expansion = 1.4
            else:
                expansion = 2.0
            for viaPos in self.viaPointsSafe:
                start_rect = pcbnew.wxPoint(
                    viaPos[0] - local_offset * expansion,
                    viaPos[1] - local_offset * expansion,
                )
                size_rect = pcbnew.wxSize(
                    2 * expansion * local_offset, 2 * expansion * local_offset
                )
                wxLogDebug(
                    str(pcbnew.ToMM(start_rect)) + "::" + str(pcbnew.ToMM(size_rect)),
                    debug,
                )
                if hasattr(pcbnew, "DRAWSEGMENT"):
                    trk_type = pcbnew.TRACK
                else:
                    trk_type = pcbnew.PCB_TRACK
                aContained = True
                aAccuracy = 0
                track_net = track.GetNet()
                if (
                    track_net is None
                    or track_net.GetNetCode() != self.viaNetId
                    or type(track) != trk_type
                ):
                    aContained = False
                    aAccuracy = 0
                if hasattr(pcbnew, "EDA_RECT"):
                    hTest = pcbnew.EDA_RECT(start_rect, size_rect)
                elif hasattr(pcbnew, "wxPoint()"):
                    hTest = pcbnew.BOX2I(
                        pcbnew.VECTOR2I(start_rect), pcbnew.VECTOR2I(size_rect)
                    )
                else:
                    hTest = pcbnew.BOX2I(
                        pcbnew.VECTOR2I(int(start_rect.x), int(start_rect.y)),
                        pcbnew.VECTOR2I(int(size_rect.x), int(size_rect.y)),
                    )
                if track.HitTest(hTest, aContained, aAccuracy):
                    wxLogDebug("Hit on Track: viaPos:" + str(viaPos), debug)
                    viasToRemove.append(viaPos)
                    removed = True

        newPoints = [p for p in self.viaPointsSafe if p not in viasToRemove]
        self.viaPointsSafe = newPoints
        return removed

    def DoKeyPress(self, event):
        if event.GetKeyCode() == wx.WXK_RETURN:
            self.mainDlg.EndModal(wx.ID_OK)
        else:
            event.Skip()

    def selfToMainDialog(self):
        self.mainDlg.lstLayer.SetItems(list(self.layerMap.values()))
        self.mainDlg.lstLayer.SetSelection(self.layerId)
        self.mainDlg.txtNetFilter.SetItems(self.netFilterList)
        self.mainDlg.txtNetFilter.SetSelection(self.netFilterList.index(self.netFilter))
        self.mainDlg.txtViaOffset.SetValue(str(pcbnew.ToMM(self.viaOffset)))
        self.mainDlg.txtViaPitch.SetValue(str(pcbnew.ToMM(self.viaPitch)))
        self.mainDlg.txtViaDrill.SetValue(str(pcbnew.ToMM(self.viaDrill)))
        self.mainDlg.txtViaSize.SetValue(str(pcbnew.ToMM(self.viaSize)))
        self.mainDlg.txtViaOffset.Bind(wx.EVT_KEY_DOWN, self.DoKeyPress)
        self.mainDlg.txtViaPitch.Bind(wx.EVT_KEY_DOWN, self.DoKeyPress)
        self.mainDlg.txtViaDrill.Bind(wx.EVT_KEY_DOWN, self.DoKeyPress)
        self.mainDlg.txtViaSize.Bind(wx.EVT_KEY_DOWN, self.DoKeyPress)

        self.mainDlg.lstViaNet.SetItems(
            [item.GetNetname() for item in self.netMap.values()]
        )
        for i, item in enumerate(self.netMap.values()):
            if self.mainDlg.lstViaNet.GetString(i) in ["GND", "/GND"]:
                self.mainDlg.lstViaNet.SetSelection(i)
                break
        if not (hasattr(pcbnew, "DRAWSEGMENT")) and temporary_fix:
            self.mainDlg.chkNetFilter.Enable(False)
        self.mainDlg.chkNetFilter.SetValue(self.isNetFilterChecked)
        self.mainDlg.txtNetFilter.Enable(self.isNetFilterChecked)
        self.mainDlg.chkLayer.SetValue(self.isLayerChecked)
        self.mainDlg.lstLayer.Enable(self.isLayerChecked)
        self.mainDlg.chkIncludeDrawing.SetValue(self.isIncludeDrawingChecked)
        self.mainDlg.chkIncludeSelection.SetValue(self.isIncludeSelectionChecked)
        self.mainDlg.chkDebugDump.SetValue(self.isDebugDumpChecked)
        self.mainDlg.chkRemoveViasWithClearanceViolation.SetValue(
            self.isRemoveViasWithClearanceViolationChecked
        )
        self.mainDlg.chkSameNetZoneViasOnly.SetValue(self.isSameNetZoneViasOnlyChecked)
        self.mainDlg.m_buttonDelete.Bind(wx.EVT_BUTTON, self.onDeleteClick)
        self.mainDlg.chkSameNetZoneViasOnly.Hide()

    def mainDialogToSelf(self):
        self.netFilter = self.mainDlg.txtNetFilter.GetValue()
        if len(list(self.layerMap.keys())) > 0:
            self.layerId = list(self.layerMap.keys())[
                self.mainDlg.lstLayer.GetSelection()
            ]
        self.viaOffset = pcbnew.FromMM(
            float(self.mainDlg.txtViaOffset.GetValue().replace(",", "."))
        )
        self.viaPitch = pcbnew.FromMM(
            float(self.mainDlg.txtViaPitch.GetValue().replace(",", "."))
        )
        self.viaDrill = pcbnew.FromMM(
            float(self.mainDlg.txtViaDrill.GetValue().replace(",", "."))
        )
        self.viaSize = pcbnew.FromMM(
            float(self.mainDlg.txtViaSize.GetValue().replace(",", "."))
        )
        if len(list(self.netMap.keys())) > 0:
            self.viaNetId = list(self.netMap.keys())[
                self.mainDlg.lstViaNet.GetSelection()
            ]
        self.isNetFilterChecked = self.mainDlg.chkNetFilter.GetValue()
        self.isLayerChecked = self.mainDlg.chkLayer.GetValue()
        self.isIncludeDrawingChecked = self.mainDlg.chkIncludeDrawing.GetValue()
        self.isIncludeSelectionChecked = self.mainDlg.chkIncludeSelection.GetValue()
        self.isDebugDumpChecked = self.mainDlg.chkDebugDump.GetValue()
        self.isSameNetZoneViasOnlyChecked = (
            self.mainDlg.chkSameNetZoneViasOnly.GetValue()
        )
        self.isRemoveViasWithClearanceViolationChecked = (
            self.mainDlg.chkRemoveViasWithClearanceViolation.GetValue()
        )

    def Run(self):
        self.boardObj = pcbnew.GetBoard()
        self.boardDesignSettingsObj = self.boardObj.GetDesignSettings()
        self.boardPath = os.path.dirname(os.path.realpath(self.boardObj.GetFileName()))
        self.layerMap = self.getLayerMap()

        if not (hasattr(pcbnew, "DRAWSEGMENT")) and temporary_fix:
            self.highlightedNetId = -1
        else:
            if hasattr(self.boardObj, "GetHighLightNetCodes"):
                try:
                    hl_codes = self.boardObj.GetHighLightNetCodes()
                    self.highlightedNetId = int(hl_codes) if hl_codes != 0 else -1
                except:
                    self.highlightedNetId = -1
            else:
                self.highlightedNetId = self.boardObj.GetHighLightNetCode()

        self.netMap = self.getNetMap()
        self.netFilterList = self.createNetFilterSuggestions()

        if self.highlightedNetId != -1 and self.highlightedNetId in self.netMap:
            self.netFilter = self.netMap[self.highlightedNetId].GetNetname()
        elif len(self.netFilterList) > 0:
            self.netFilter = self.netFilterList[0]
        else:
            self.netFilter = "*"

        self.viaSize = self.boardDesignSettingsObj.GetCurrentViaSize()
        self.layerId = 0
        self.viaDrill = self.boardDesignSettingsObj.GetCurrentViaDrill()
        self.viaPitch = pcbnew.FromMM(1.3)
        self.viaOffset = pcbnew.FromMM(1.3)
        self.viaNetId = 0
        self.isNetFilterChecked = 1 if self.highlightedNetId != -1 else 0

        self.isLayerChecked = 0
        self.isIncludeDrawingChecked = 0
        self.isIncludeSelectionChecked = 1
        self.isDebugDumpChecked = 0
        self.isRemoveViasWithClearanceViolationChecked = 0
        self.isSameNetZoneViasOnlyChecked = 0

        self.mainDlg = MainDialog(None)
        self.selfToMainDialog()
        self.local_config_file = os.path.join(
            os.path.dirname(__file__), "vf_config.ini"
        )
        config = configparser.ConfigParser()
        config.read(self.local_config_file)

        if hasattr(self.boardObj, "m_Uuid"):
            self.mainDlg.m_buttonDelete.Disable()
            self.mainDlg.m_buttonDelete.SetToolTip(
                "过孔围栏放置在组中,\n要删除过孔围栏，请直接删除该组"
            )

        reply = self.mainDlg.ShowModal()

        if reply == wx.ID_OK:
            self.mainDialogToSelf()
            lineObjects = []
            arcObjects = []

            if self.isIncludeSelectionChecked:
                if hasattr(pcbnew, "DRAWSEGMENT"):
                    trk_type = pcbnew.TRACK
                else:
                    trk_type = pcbnew.PCB_TRACK
                    trk_arc = pcbnew.PCB_ARC
                wx.LogMessage("过孔围栏: 正在扫描选中轨道...")

                try:
                    selection = pcbnew.GetCurrentSelection()
                except Exception:
                    selection = []

                selected_count = 0

                for item in selection:
                    sel_type = type(item).__name__
                    wx.LogMessage("过孔围栏: 选中对象类型={}".format(sel_type))
                    selected_count += 1
                    if isinstance(item, pcbnew.PCB_ARC):
                        arcObjects.append(item)
                        wx.LogMessage("过孔围栏: 已添加到弧线对象列表")
                    elif type(item) is trk_type:
                        lineObjects.append(item)
                        wx.LogMessage("过孔围栏: 已添加到直线对象列表")

                wx.LogMessage(
                    "过孔围栏: 总选中数={}, 直线对象={}, 弧线对象={}".format(
                        selected_count, len(lineObjects), len(arcObjects)
                    )
                )

            elif self.isNetFilterChecked:
                netRegex = self.regExFromSimpleEx(self.netFilter)
                for netId in self.netMap:
                    if re.match(netRegex, self.netMap[netId].GetNetname()):
                        for trackObject in self.boardObj.TracksInNet(netId):
                            if hasattr(pcbnew, "DRAWSEGMENT"):
                                trk_type = pcbnew.TRACK
                            else:
                                trk_type = pcbnew.PCB_TRACK
                                trk_arc = pcbnew.PCB_ARC
                            if isinstance(trackObject, pcbnew.PCB_ARC):
                                arcObjects += [trackObject]
                            elif type(trackObject) is trk_type:
                                lineObjects += [trackObject]

            if self.isIncludeDrawingChecked:
                if hasattr(self.boardObj.GetDrawings, "GetFirst"):
                    boardItem = self.boardObj.GetDrawings().GetFirst()
                else:
                    self.boardObj.GetDrawings().sort
                    boardItem = self.boardObj.GetDrawings()[0]
                    boardItems = self.boardObj.GetDrawings()
                i = 0
                while boardItem is not None:
                    if hasattr(pcbnew, "DRAWSEGMENT"):
                        res = pcbnew.DRAWSEGMENT.ClassOf(boardItem)
                    else:
                        res = pcbnew.PCB_SHAPE().ClassOf(boardItem)
                    if res:
                        drawingObject = boardItem.Cast()
                        if drawingObject.GetShape() == pcbnew.S_SEGMENT:
                            lineObjects += [drawingObject]
                    if hasattr(pcbnew, "DRAWSEGMENT"):
                        boardItem = boardItem.Next()
                    else:
                        if i < len(boardItems) - 1:
                            i += 1
                            boardItem = self.boardObj.GetDrawings()[i]
                        else:
                            boardItem = None

        if self.isLayerChecked:
            wx.LogMessage(
                "过孔围栏: 正在按层过滤, 目标层ID={}, 名称={}".format(
                    self.layerId, self.boardObj.GetLayerName(self.layerId)
                )
            )

            filtered_lineObjects = []
            for lineObject in lineObjects:
                if hasattr(lineObject, "IsOnLayer"):
                    if lineObject.IsOnLayer(self.layerId):
                        filtered_lineObjects.append(lineObject)
                elif hasattr(lineObject, "GetLayer"):
                    if lineObject.GetLayer() == self.layerId:
                        filtered_lineObjects.append(lineObject)

            filtered_arcObjects = []
            for arcObject in arcObjects:
                if hasattr(arcObject, "IsOnLayer"):
                    if arcObject.IsOnLayer(self.layerId):
                        filtered_arcObjects.append(arcObject)
                elif hasattr(arcObject, "GetLayer"):
                    if arcObject.GetLayer() == self.layerId:
                        filtered_arcObjects.append(arcObject)

            wx.LogMessage(
                "过孔围栏: 层过滤后 - 直线对象={}, 弧线对象={}".format(
                    len(filtered_lineObjects), len(filtered_arcObjects)
                )
            )
            lineObjects = filtered_lineObjects
            arcObjects = filtered_arcObjects

        self.pathList = []
        seenPaths = set()

        wx.LogMessage(
            "过孔围栏: 处理过滤后对象 - 直线={}, 弧线={}".format(
                len(lineObjects), len(arcObjects)
            )
        )

        # 处理直线对象（使用过滤后的列表）
        for obj in lineObjects:
            start = obj.GetStart()
            end = obj.GetEnd()
            if hasattr(start, "x"):
                s_x, s_y = int(start.x), int(start.y)
                e_x, e_y = int(end.x), int(end.y)
            else:
                s_x, s_y = int(start[0]), int(start[1])
                e_x, e_y = int(end[0]), int(end[1])
            path_key = (s_x, s_y, e_x, e_y)
            if path_key not in seenPaths:
                seenPaths.add(path_key)
                self.pathList.append([[s_x, s_y], [e_x, e_y]])
                wx.LogMessage(
                    "过孔围栏: 添加直线 [{},{}] -> [{},{}]".format(s_x, s_y, e_x, e_y)
                )

        # 处理弧线对象（使用过滤后的列表）
        for obj in arcObjects:
            start = obj.GetStart()
            end = obj.GetEnd()
            md = obj.GetMid()
            width = obj.GetWidth()
            layer = obj.GetLayerSet()
            cnt, rad = getCircleCenterRadius(start, end, md)
            segNBR = 12
            pts = create_round_pts(start, end, cnt, rad, layer, width, None, segNBR)
            wx.LogMessage("过孔围栏: 弧线离散成{}段".format(len(pts) - 1))
            # 强制使用原始坐标作为首尾点，确保与相邻线段精确连接
            start_x = int(start.x) if hasattr(start, "x") else int(start[0])
            start_y = int(start.y) if hasattr(start, "y") else int(start[1])
            end_x = int(end.x) if hasattr(end, "x") else int(end[0])
            end_y = int(end.y) if hasattr(end, "y") else int(end[1])
            for i in range(len(pts) - 1):
                p1 = pts[i]
                p2 = pts[i + 1]
                # 第一段：起点使用原始坐标
                if i == 0:
                    p1_x, p1_y = start_x, start_y
                else:
                    p1_x, p1_y = round(p1.x), round(p1.y)
                # 最后一段：终点使用原始坐标
                if i == len(pts) - 2:
                    p2_x, p2_y = end_x, end_y
                else:
                    p2_x, p2_y = round(p2.x), round(p2.y)
                self.pathList.append([[p1_x, p1_y], [p2_x, p2_y]])

        wx.LogMessage("过孔围栏: pathList长度={}".format(len(self.pathList)))

        try:
            viaPoints = generateViaFence(self.pathList, self.viaOffset, self.viaPitch)
        except Exception as exc:
            wx.LogMessage("过孔围栏: 生成直线过孔时出错: %s" % str(exc))
            import traceback

            wx.LogMessage(traceback.format_exc())
            viaPoints = []

        if self.isDebugDumpChecked:
            self.viaPoints = viaPoints
            self.dumpJSON(
                os.path.join(
                    self.boardPath, time.strftime("viafence-%Y%m%d-%H%M%S.json")
                )
            )

        removed = False
        if self.isRemoveViasWithClearanceViolationChecked:
            wx.LogMessage(
                "过孔围栏: 检查过孔间隙冲突，原始过孔数: {}".format(len(viaPoints))
            )
            viaPointsSafe = []
            for i, v in enumerate(viaPoints):
                collision_found = False
                tolerance = 1 + 0.2
                for j, vn in enumerate(viaPoints[i + 1 :]):
                    if distance(
                        pcbnew.wxPoint(v[0], v[1]), pcbnew.wxPoint(vn[0], vn[1])
                    ) < int(self.viaSize * tolerance):
                        collision_found = True
                if not collision_found:
                    viaPointsSafe.append(v)
            wx.LogMessage(
                "过孔围栏: 过孔间距检查后剩余: {} 个".format(len(viaPointsSafe))
            )
            self.viaPointsSafe = viaPointsSafe
            removed = self.checkPads()
            remvd = self.checkTracks()
            removed = removed or remvd
        else:
            self.viaPointsSafe = viaPoints

        wx.LogMessage("过孔围栏: 最终过孔数量: {}".format(len(self.viaPointsSafe)))

        if len(self.viaPointsSafe) == 0:
            wx.LogMessage("过孔围栏: 错误 - 未生成任何过孔! 请检查是否选择了线条")

        viaObjList = self.createVias(
            self.viaPointsSafe,
            self.viaDrill,
            self.viaSize,
            self.viaNetId,
            self.layerId,
        )

        wx.LogMessage("过孔围栏: 已创建 {} 个过孔".format(len(viaObjList)))

        via_nbr = len(self.viaPointsSafe)
        msg = "已放置 {0:} 个过孔围栏。\n\u26a0 请运行 DRC 检查。".format(str(via_nbr))
        if removed:
            msg += "\n\u281b 已移除违反间距规则的过孔。"
            wx.LogMessage(msg)

        elif reply == wx.ID_DELETE:
            target_tracks = filter(
                lambda x: (x.Type() == pcbnew.PCB_VIA_T) and (x.GetTimeStamp() == 55),
                self.boardObj.GetTracks(),
            )
            target_tracks_cp = list(target_tracks)
            l = len(target_tracks_cp)
            for i in range(l):
                self.boardObj.RemoveNative(target_tracks_cp[i])

        self.local_config_file = os.path.join(
            os.path.dirname(__file__), "vf_config.ini"
        )
        config = configparser.ConfigParser()
        config.read(self.local_config_file)

        config["params"]["offset"] = self.mainDlg.txtViaOffset.GetValue()
        config["params"]["pitch"] = self.mainDlg.txtViaPitch.GetValue()
        config["params"]["via_drill"] = self.mainDlg.txtViaDrill.GetValue()
        config["params"]["via_size"] = self.mainDlg.txtViaSize.GetValue()

        config["options"]["include_selected"] = str(
            self.mainDlg.chkIncludeSelection.GetValue()
        )
        config["options"]["include_drawings"] = str(
            self.mainDlg.chkIncludeDrawing.GetValue()
        )
        config["options"]["remove_violations"] = str(
            self.mainDlg.chkRemoveViasWithClearanceViolation.GetValue()
        )

        with open(self.local_config_file, "w") as configfile:
            config.write(configfile)

        self.mainDlg.Destroy()
