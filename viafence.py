#!/usr/bin/env python

# Copyright 2017 Simon Kuppers https://github.com/skuep/
# Copyright 2019 Maurice https://github.com/easyw/

# Modified for KiCad v10 compatibility - replaced pyclipper with pure Python implementation

# GNU GENERAL PUBLIC LICENSE
# Version 3, 29 June 2007

import math
from bisect import bisect_left
import wx
import pcbnew


def verbose(object, *args, **kwargs):
    global verboseFunc
    verboseFunc(object, *args, **kwargs)


# Returns the slope of a line
def getLineSlope(line):
    return math.atan2(line[0][1] - line[1][1], line[0][0] - line[1][0])


# Returns the length of a line
def getLineLength(line):
    return math.hypot(line[0][0] - line[1][0], line[0][1] - line[1][1])


# Returns a sub path in a path with a path specification (startIdx, stopIdx)
def getSubPath(path, pathSpec):
    listModulus = len(path)
    if pathSpec[1] < pathSpec[0]:
        pathSpec[1] += listModulus
    return [path[i % listModulus] for i in range(pathSpec[0], pathSpec[1] + 1)]


# Returns a list of subpaths with a list of path specifications
def getSubPaths(path, pathSpecList):
    return [
        getSubPath(path, pathSpec)
        for pathSpec in pathSpecList
        if (pathSpec[0] != pathSpec[1])
    ]


# Splits a path using a list of indices representing points on the path
def splitPathByPoints(path, splitList):
    pathSpecList = [
        [splitList[item], splitList[item + 1]] for item in range(0, len(splitList) - 1)
    ]
    return getSubPaths(path, pathSpecList)


# Splits a path around a list of list of indices representing a subpath within the original path
def splitPathByPaths(path, splitList):
    pathSpecList = [
        [splitList[item][-1], splitList[(item + 1) % len(splitList)][0]]
        for item in range(0, len(splitList))
    ]
    return getSubPaths(path, pathSpecList)


# Return a cumulative distance vector representing the distance travelled along
# the path at each path vertex
def getPathCumDist(path):
    cumDist = [0.0]
    for vertexId in range(1, len(path)):
        cumDist += [cumDist[-1] + getLineLength([path[vertexId], path[vertexId - 1]])]
    return cumDist


# Return a list of all vertex indices where the angle between
# the two lines connected to the vertex deviate from a straight
# path more by the tolerance angle in degrees
def getPathVertices(path, angleTolerance):
    angleTolerance = angleTolerance * math.pi / 180
    vertices = []
    for vertexIdx in range(1, len(path) - 1):
        prevSlope = getLineSlope([path[vertexIdx + 1], path[vertexIdx]])
        nextSlope = getLineSlope([path[vertexIdx - 1], path[vertexIdx]])
        deviationAngle = abs(prevSlope - nextSlope) - math.pi
        if abs(deviationAngle) > angleTolerance:
            vertices += [vertexIdx]
    return vertices


# Uses the cross product to check if a point is on a line defined by two other points
def isPointOnLine(point, line):
    cross = (line[1][1] - point[1]) * (line[0][0] - point[0]) - (
        line[1][0] - point[0]
    ) * (line[0][1] - point[1])
    # Use tolerance for floating point comparison (larger tolerance for big coordinates)
    crossTolerance = 100.0
    if (
        (
            (line[0][0] <= point[0] <= line[1][0])
            or (line[1][0] <= point[0] <= line[0][0])
        )
        and (
            (line[0][1] <= point[1] <= line[1][1])
            or (line[1][1] <= point[1] <= line[0][1])
        )
        and (abs(cross) <= crossTolerance)
    ):
        return True
    return False


# Returns a list of path indices touching any item in a list of points
def getPathsThroughPoints(path, pointList):
    touchingPaths = []
    for vertexIdx in range(0, len(path)):
        fromIdx = vertexIdx
        toIdx = (vertexIdx + 1) % len(path)
        for point in pointList:
            cross = (path[toIdx][1] - point[1]) * (path[fromIdx][0] - point[0]) - (
                path[toIdx][0] - point[0]
            ) * (path[fromIdx][1] - point[1])
            inX = (
                min(path[fromIdx][0], path[toIdx][0])
                <= point[0]
                <= max(path[fromIdx][0], path[toIdx][0])
            )
            inY = (
                min(path[fromIdx][1], path[toIdx][1])
                <= point[1]
                <= max(path[fromIdx][1], path[toIdx][1])
            )
            if inX and inY and abs(cross) <= 100.0:
                touchingPaths += [[fromIdx, toIdx]]
                break
    return touchingPaths


# A small linear interpolation class
class LineInterpolator(object):
    def __init__(self, x_list, y_list):
        self.x_list, self.y_list = x_list, y_list
        intervals = zip(x_list, x_list[1:], y_list, y_list[1:])
        self.slopes = [(y2 - y1) / (x2 - x1) for x1, x2, y1, y2 in intervals]

    def __call__(self, x):
        i = bisect_left(self.x_list, x) - 1
        return self.y_list[i] + self.slopes[i] * (x - self.x_list[i])


# Interpolate a path with (x,y) vertices using a third parameter t
class PathInterpolator:
    def __init__(self, t, path):
        x = [vertex[0] for vertex in path]
        y = [vertex[1] for vertex in path]
        self.xInterp = LineInterpolator(t, x)
        self.yInterp = LineInterpolator(t, y)

    def __call__(self, t):
        return [self.xInterp(t), self.yInterp(t)]


# ===== Pure Python replacement for pyclipper functions =====


def normalizeAngle(angle):
    """Normalize angle to [0, 2*pi)"""
    while angle < 0:
        angle += 2 * math.pi
    while angle >= 2 * math.pi:
        angle -= 2 * math.pi
    return angle


def getLineOffset(line, offset):
    """Get offset line (parallel line at distance offset)"""
    x1, y1 = line[0]
    x2, y2 = line[1]
    dx = x2 - x1
    dy = y2 - y1
    length = math.hypot(dx, dy)
    if length < 1e-9:
        return [line[0], line[1]]

    # Normal vector (perpendicular)
    nx = -dy / length * offset
    ny = dx / length * offset

    return [[x1 + nx, y1 + ny], [x2 + nx, y2 + ny]]


def linesIntersect(line1, line2):
    """Find intersection of two lines, return None if parallel"""
    x1, y1 = line1[0]
    x2, y2 = line1[1]
    x3, y3 = line2[0]
    x4, y4 = line2[1]

    denom = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
    if abs(denom) < 1e-9:
        return None

    px = ((x1 * y2 - y1 * x2) * (x3 - x4) - (x1 - x2) * (x3 * y4 - y3 * x4)) / denom
    py = ((x1 * y2 - y1 * x2) * (y3 - y4) - (y1 - y2) * (x3 * y4 - y3 * x4)) / denom

    return [px, py]


def expandPathToPolygon(path, offset):
    if len(path) < 2:
        return []

    if len(path) == 2:
        line = [path[0], path[1]]
        left_line = getLineOffset(line, offset)
        right_line = getLineOffset(line, -offset)
        polygon = [
            left_line[0],
            left_line[1],
            right_line[1],
            right_line[0],
        ]
        return polygon

    left_points = []
    right_points = []

    for i in range(len(path) - 1):
        p1 = path[i]
        p2 = path[i + 1]
        dx = p2[0] - p1[0]
        dy = p2[1] - p1[1]
        length = math.hypot(dx, dy)

        if length < 1:
            continue

        nx = -dy / length
        ny = dx / length

        if i == 0:
            left_points.append([p1[0] + nx * offset, p1[1] + ny * offset])
            right_points.append([p1[0] - nx * offset, p1[1] - ny * offset])

        left_points.append([p2[0] + nx * offset, p2[1] + ny * offset])
        right_points.append([p2[0] - nx * offset, p2[1] - ny * offset])

    if len(left_points) < 2:
        left_points = [path[0], path[-1]]
    if len(right_points) < 2:
        right_points = [path[0], path[-1]]

    polygon = left_points + right_points[::-1]
    return polygon


def expandPathsToPolygons(pathList, offset):
    """Expand paths to polygons with offset (replaces pyclipper)"""
    if not pathList:
        return []

    mergedPaths = []
    for path in pathList:
        merged = False
        for i, existing in enumerate(mergedPaths):
            if (
                abs(existing[-1][0] - path[0][0]) < 50
                and abs(existing[-1][1] - path[0][1]) < 50
            ):
                mergedPaths[i] = existing + path[1:]
                merged = True
                break
            elif (
                abs(path[-1][0] - existing[0][0]) < 50
                and abs(path[-1][1] - existing[0][1]) < 50
            ):
                mergedPaths[i] = path + existing[1:]
                merged = True
                break
        if not merged:
            mergedPaths.append(path)

    polygons = []
    for path in mergedPaths:
        if len(path) >= 2:
            polygon = expandPathToPolygon(path, offset)
            if polygon:
                polygons.append(polygon)
    return polygons


def isPointInPolygon(point, polygon):
    """Ray casting algorithm to check if point is inside polygon."""
    x, y = point
    n = len(polygon)
    inside = False

    if n < 3:
        return False

    p1x, p1y = polygon[0]
    for i in range(1, n + 1):
        p2x, p2y = polygon[i % n]

        # Check if point is on the edge
        if min(p1x, p2x) <= x <= max(p1x, p2x) and min(p1y, p2y) <= y <= max(p1y, p2y):
            # Check if point is on the line segment
            if p2x - p1x == 0:  # Vertical line
                if abs(x - p1x) < 1e-9:
                    return True
            else:
                # Check if point is on line
                slope = (p2y - p1y) / (p2x - p1x)
                expected_y = p1y + slope * (x - p1x)
                if abs(y - expected_y) < 1e-9:
                    return True

        # Ray casting
        if (p1y > y) != (p2y > y):
            xinters = (p2x - p1x) * (y - p1y) / (p2y - p1y) + p1x
            if xinters > x:
                inside = not inside

        p1x, p1y = p2x, p2y

    return inside


def polygonArea(polygon):
    """Calculate polygon area using shoelace formula"""
    area = 0
    n = len(polygon)
    for i in range(n):
        j = (i + 1) % n
        area += polygon[i][0] * polygon[j][1]
        area -= polygon[j][0] * polygon[i][1]
    return area / 2


def isPolygonClockwise(polygon):
    """Check if polygon vertices are in clockwise order"""
    return polygonArea(polygon) < 0


def clipPolygonWithPolygons(path, clipPathList):
    """Simplified polygon clipping - returns path minus clip regions"""
    # For via fence, we actually don't need complex clipping
    # Just return the original path if no simple clipping applies
    if not clipPathList:
        return [path]

    # Simple approach: remove vertices that fall inside clip polygons
    result = []
    for vertex in path:
        inside_clip = False
        for clipPath in clipPathList:
            if isPointInPolygon(vertex, clipPath):
                inside_clip = True
                break
        if not inside_clip:
            result.append(vertex)

    return [result] if result else []


def polygonsIntersect(poly1, poly2):
    """Check if two polygons intersect"""
    # Check if any vertex of poly1 is inside poly2
    for vertex in poly1:
        if isPointInPolygon(vertex, poly2):
            return True
    # Check if any vertex of poly2 is inside poly1
    for vertex in poly2:
        if isPointInPolygon(vertex, poly1):
            return True
    return False


def unionPolygons(pathList):
    """Simplified polygon union - just returns concatenated polygons for via fence"""
    # For via fence generator, we don't actually need true geometric union
    # We just need to return all polygons
    if not pathList:
        return []

    # Simple concatenation approach
    result = []
    for path in pathList:
        if path:
            result.append(path)
    return result


def getPathsInsidePolygon(pathList, polygon):
    """Filter paths to only include those inside polygon"""
    filteredPathList = []
    for path in pathList:
        allVerticesInside = True
        for vertex in path:
            if not isPointInPolygon(vertex, polygon):
                allVerticesInside = False
                break
        if allVerticesInside:
            filteredPathList += [path]
    return filteredPathList


# Distribute Points along a path with equal spacing
def distributeAlongPath(path, minimumSpacing):
    distList = getPathCumDist(path)
    if distList[-1] < minimumSpacing:
        return []
    nPoints = int(math.floor(distList[-1] / minimumSpacing))
    if nPoints < 1:
        return []
    ptInterp = PathInterpolator(distList, path)
    return [ptInterp(ptIdx * distList[-1] / nPoints) for ptIdx in range(1, nPoints)]


# Find the leaf vertices in a list of paths
def getLeafVertices(pathList):
    allVertices = [vertex for path in pathList for vertex in path]
    leafVertices = []
    leafVertexSlopes = []

    for path in pathList:
        for vertexIdx in [0, -1]:
            if allVertices.count(path[vertexIdx]) == 1:
                leafVertex = path[vertexIdx]
                neighbourVertex = path[[1, -2][vertexIdx]]
                leafVertices += [leafVertex]
                leafVertexSlopes += [getLineSlope([neighbourVertex, leafVertex])]

    if not leafVertices and pathList:
        for path in pathList:
            if len(path) >= 2:
                leafVertices.append(path[0])
                leafVertexSlopes.append(getLineSlope([path[1], path[0]]))
                leafVertices.append(path[-1])
                leafVertexSlopes.append(getLineSlope([path[-2], path[-1]]))

    return leafVertices, leafVertexSlopes


# Rotate and Translate a list of vertices
def transformVertices(vertexList, offset, angle):
    return [
        [
            round(
                offset[0] + math.cos(angle) * vertex[0] - math.sin(angle) * vertex[1]
            ),
            round(
                offset[1] + math.sin(angle) * vertex[0] + math.cos(angle) * vertex[1]
            ),
        ]
        for vertex in vertexList
    ]


# Trims a polygon flush around the given vertices
def trimFlushPolygonAtVertices(path, vertexList, vertexSlopes, radius):
    const = 0.414
    trimPoly = [
        [0, -radius],
        [0, 0],
        [0, radius],
        [-const * radius, radius],
        [-radius, const * radius],
        [-radius, -const * radius],
        [-const * radius, -radius],
    ]
    trimPolys = [
        transformVertices(trimPoly, vertexPos, vertexSlope)
        for vertexPos, vertexSlope in zip(vertexList, vertexSlopes)
    ]

    trimPolys = unionPolygons(trimPolys)

    verbose(trimPolys, isPolygons=True)

    return clipPolygonWithPolygons(path, trimPolys)


def generateViaFence(pathList, viaOffset, viaPitch, vFunc=lambda *args, **kwargs: None):
    global verboseFunc
    verboseFunc = vFunc
    viaPoints = []

    wx.LogMessage("viafence: pathList长度={}".format(len(pathList)))

    pathList = [path for path in pathList if getLineLength(path) > 0]

    if not pathList:
        return viaPoints

    totalLength = sum(getLineLength(p) for p in pathList)
    avgSegLength = totalLength / len(pathList) if pathList else 0
    isShortSegments = avgSegLength < viaPitch * 0.5

    wx.LogMessage(
        "viafence: 平均段长度={:.2f}, 短段模式={}".format(avgSegLength, isShortSegments)
    )

    return generateViaFenceSimple(pathList, viaOffset, viaPitch)


def generateViaFenceSimple(pathList, viaOffset, viaPitch):
    wx.LogMessage("viafence: 使用简化模式处理曲线")
    viaPoints = []
    allEndpoints = set()

    if not pathList:
        return viaPoints

    # 容差比较函数：用于判断两个点是否足够接近（容差100单位，约0.1mm）
    def points_match(p1, p2, tolerance=100):
        return abs(p1[0] - p2[0]) < tolerance and abs(p1[1] - p2[1]) < tolerance

    # 将所有路径段合并成一组
    # 先按原始顺序尝试连接，使用容差比较
    pathGroups = []
    currentGroup = list(pathList[0]) if pathList else []

    for i in range(1, len(pathList)):
        path = pathList[i]
        if len(path) < 2:
            continue
        # 使用容差比较替代精确相等比较
        if points_match(currentGroup[-1], path[0]):
            currentGroup.extend(path[1:])
        else:
            pathGroups.append(currentGroup)
            currentGroup = list(path)
    pathGroups.append(currentGroup)

    # 如果产生多个组，尝试通过反向匹配再次合并
    # 这样可以处理路径方向不一致的情况
    if len(pathGroups) > 1:
        mergedGroups = []
        merged = [False] * len(pathGroups)
        for i in range(len(pathGroups)):
            if merged[i]:
                continue
            currentGroup = list(pathGroups[i])
            merged[i] = True
            changed = True
            while changed:
                changed = False
                for j in range(len(pathGroups)):
                    if merged[j] or i == j:
                        continue
                    # 尝试正向连接：currentGroup尾部 -> pathGroups[j]头部
                    if points_match(currentGroup[-1], pathGroups[j][0]):
                        currentGroup.extend(pathGroups[j][1:])
                        merged[j] = True
                        changed = True
                    # 尝试反向连接：currentGroup尾部 -> pathGroups[j]尾部
                    elif points_match(currentGroup[-1], pathGroups[j][-1]):
                        currentGroup.extend(pathGroups[j][-2::-1])
                        merged[j] = True
                        changed = True
                    # 尝试前置连接：pathGroups[j]尾部 -> currentGroup头部
                    elif points_match(pathGroups[j][-1], currentGroup[0]):
                        currentGroup = pathGroups[j][:-1] + currentGroup
                        merged[j] = True
                        changed = True
                    # 尝试前置反向连接：pathGroups[j]头部 -> currentGroup头部
                    elif points_match(pathGroups[j][0], currentGroup[0]):
                        currentGroup = pathGroups[j][::-1][:-1] + currentGroup
                        merged[j] = True
                        changed = True
            mergedGroups.append(currentGroup)
        pathGroups = mergedGroups

    wx.LogMessage("viafence: 合并后路径组数={}".format(len(pathGroups)))

    for group in pathGroups:
        if len(group) < 2:
            continue

        leftFence = []
        rightFence = []
        for i in range(len(group) - 1):
            p1 = group[i]
            p2 = group[i + 1]
            dx = p2[0] - p1[0]
            dy = p2[1] - p1[1]
            segLength = math.hypot(dx, dy)
            if segLength < 1:
                continue
            nx = -dy / segLength
            ny = dx / segLength
            leftFence.append([p1[0] + nx * viaOffset, p1[1] + ny * viaOffset])
            rightFence.append([p1[0] - nx * viaOffset, p1[1] - ny * viaOffset])

        if len(group) >= 2:
            p1 = group[-2]
            lastPt = group[-1]
            dx = lastPt[0] - p1[0]
            dy = lastPt[1] - p1[1]
            segLength = math.hypot(dx, dy)
            if segLength > 0:
                nx = -dy / segLength
                ny = dx / segLength
                leftFence.append(
                    [lastPt[0] + nx * viaOffset, lastPt[1] + ny * viaOffset]
                )
                rightFence.append(
                    [lastPt[0] - nx * viaOffset, lastPt[1] - ny * viaOffset]
                )

        if len(leftFence) >= 2:
            for pt in distributeAlongPath(leftFence, viaPitch):
                key = (round(pt[0]), round(pt[1]))
                if key not in allEndpoints:
                    allEndpoints.add(key)
                    viaPoints.append(pt)

        if len(rightFence) >= 2:
            for pt in distributeAlongPath(rightFence, viaPitch):
                key = (round(pt[0]), round(pt[1]))
                if key not in allEndpoints:
                    allEndpoints.add(key)
                    viaPoints.append(pt)

    wx.LogMessage("viafence: 简化模式生成{}个过孔点".format(len(viaPoints)))
    return viaPoints


# Helper functions for arc generation
def create_round_pts(sp, ep, cntr, rad, layer, width, Nn, N_SEGMENTS):
    start_point = sp
    end_point = ep
    pos = sp
    next_pos = ep
    a1 = getAngleRadians(cntr, sp)
    a2 = getAngleRadians(cntr, ep)

    if (a2 - a1) > 0 and abs(a2 - a1) > math.radians(180):
        deltaA = -(math.radians(360) - (a2 - a1)) / N_SEGMENTS
    elif (a2 - a1) < 0 and abs(a2 - a1) > math.radians(180):
        deltaA = (math.radians(360) - abs(a2 - a1)) / N_SEGMENTS
    else:
        deltaA = (a2 - a1) / N_SEGMENTS
    delta = deltaA

    points = []
    for ii in range(N_SEGMENTS + 1):
        points.append(pos)
        prv_pos = pos
        pos = rotatePoint(rad, a1, delta, cntr)
        delta = delta + deltaA
    return points


def getCircleCenterRadius(sp, ep, ip):
    """Function to find the circle on which the given three points lie"""
    x1 = float(sp.x)
    y1 = float(sp.y)
    x2 = float(ep.x)
    y2 = float(ep.y)
    x3 = float(ip.x)
    y3 = float(ip.y)

    x12 = x1 - x2
    x13 = x1 - x3
    y12 = y1 - y2
    y13 = y1 - y3
    y31 = y3 - y1
    y21 = y2 - y1
    x31 = x3 - x1
    x21 = x2 - x1
    sx13 = math.pow(x1, 2) - math.pow(x3, 2)
    sy13 = math.pow(y1, 2) - math.pow(y3, 2)
    sx21 = math.pow(x2, 2) - math.pow(x1, 2)
    sy21 = math.pow(y2, 2) - math.pow(y1, 2)
    f = ((sx13) * (x12) + (sy13) * (x12) + (sx21) * (x13) + (sy21) * (x13)) // (
        2 * ((y31) * (x12) - (y21) * (x13))
    )

    g = ((sx13) * (y12) + (sy13) * (y12) + (sx21) * (y13) + (sy21) * (y13)) // (
        2 * ((x31) * (y12) - (x21) * (y13))
    )

    c = -math.pow(x1, 2) - math.pow(y1, 2) - 2 * g * x1 - 2 * f * y1
    h = -g
    k = -f
    sqr_of_r = h * h + k * k - c
    r = round(math.sqrt(sqr_of_r), 5)
    Cx = h
    Cy = k
    radius = r
    return wx.Point(int(Cx), int(Cy)), radius


def getAngleRadians(p1, p2):
    return math.atan2((p1.y - p2.y), (p1.x - p2.x))


def rotatePoint(r, sa, da, c):
    """sa, da in radians"""
    x = c.x - math.cos(sa + da) * r
    y = c.y - math.sin(sa + da) * r
    return wx.Point(int(x), int(y))
