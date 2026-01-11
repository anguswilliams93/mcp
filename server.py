from fastmcp import FastMCP
from datetime import datetime

mcp = FastMCP("server")

@mcp.tool
def get_weather(city: str) -> dict:
    """Get the current weather for a city."""
    weather_data = {
        "new york": {"temp": 72, "condition": "sunny"},
        "london": {"temp": 59, "condition": "cloudy"},
        "tokyo": {"temp": 68, "condition": "rainy"},
    }
    city_lower = city.lower()
    if city_lower in weather_data:
        return {"city": city, **weather_data[city_lower]}
    return {"city": city, "temp": 70, "condition": "unknown"}

@mcp.tool
def get_time(timezone: str = "UTC") -> str:
    """Get the current time in a specified timezone."""
    # Simplified - in production use pytz or zoneinfo
    return f"Current time ({timezone}): {datetime.now().strftime('%H:%M:%S')}"

@mcp.tool
def calculate(expression: str) -> dict:
    """Safely evaluate a mathematical expression."""
    try:
        # Only allow safe math operation
        allowed_chars = set("0123456789+-*/.() ")
        if not all(c in allowed_chars for c in expression):
            return {"error": "Invalid characters in expression"}

        result = eval(expression)  # Safe because we validated input
        return {"expression": expression, "result": result}
    except Exception as e:
        return {"error": str(e)}

@mcp.tool
def search_files(pattern: str, directory: str = ".") -> dict:
    """Search for files matching a pattern in a directory."""
    import os
    import glob

    search_path = os.path.join(directory, f"**/*{pattern}*")
    matches = glob.glob(search_path, recursive=True)
    return {
        "pattern": pattern,
        "directory": directory,
        "matches": matches[:20],  # Limit to 20 results
        "total": len(matches)
    }

@mcp.tool
def convert_units(value: float, from_unit: str, to_unit: str) -> dict:
    """Convert between common units (length, weight, temperature)."""
    conversions = {
        # Length (to meters)
        "meters": 1, "km": 1000, "miles": 1609.34, "feet": 0.3048, "inches": 0.0254,
        # Weight (to kg)
        "kg": 1, "pounds": 0.453592, "ounces": 0.0283495,
    }

    try:
        if from_unit in conversions and to_unit in conversions:
            # Convert to base unit, then to target
            base_value = value * conversions[from_unit]
            result = base_value / conversions[to_unit]
            return {"value": value, "from": from_unit, "to": to_unit, "result": result}
        return {"error": "Unsupported unit conversion"}
    except Exception as e:
        return {"error": str(e)}

@mcp.tool
def generate_random(type: str, count: int = 1, min_val: int = 1, max_val: int = 100) -> dict:
    """Generate random numbers, strings, or UUIDs."""
    import random
    import string
    import uuid

    if type == "number":
        return {"type": type, "values": [random.randint(min_val, max_val) for _ in range(count)]}
    elif type == "string":
        return {"type": type, "values": [''.join(random.choices(string.ascii_letters, k=8)) for _ in range(count)]}
    elif type == "uuid":
        return {"type": type, "values": [str(uuid.uuid4()) for _ in range(count)]}
    return {"error": "Invalid type. Use: number, string, or uuid"}

@mcp.tool
def text_stats(text: str) -> dict:
    """Analyze text and return statistics."""
    words = text.split()
    return {
        "characters": len(text),
        "words": len(words),
        "lines": len(text.splitlines()),
        "sentences": text.count('.') + text.count('!') + text.count('?'),
        "avg_word_length": sum(len(word) for word in words) / len(words) if words else 0
    }

@mcp.tool
def encode_decode(text: str, operation: str, encoding: str = "base64") -> dict:
    """Encode or decode text using various encodings."""
    import base64

    try:
        if operation == "encode":
            if encoding == "base64":
                result = base64.b64encode(text.encode()).decode()
            else:
                return {"error": "Unsupported encoding"}
        elif operation == "decode":
            if encoding == "base64":
                result = base64.b64decode(text.encode()).decode()
            else:
                return {"error": "Unsupported encoding"}
        else:
            return {"error": "Operation must be 'encode' or 'decode'"}

        return {"operation": operation, "encoding": encoding, "result": result}
    except Exception as e:
        return {"error": str(e)}

@mcp.tool
def read_file(file_path: str) -> dict:
    """Read the contents of a file and return it."""
    import os

    try:
        if not os.path.isfile(file_path):
            return {"error": f"File not found: {file_path}"}

        with open(file_path, 'r', encoding='utf-8') as f:
            content = f.read()

        # Get file extension to determine language
        _, ext = os.path.splitext(file_path)
        language_map = {
            '.py': 'python', '.js': 'javascript', '.ts': 'typescript',
            '.java': 'java', '.cpp': 'cpp', '.c': 'c', '.cs': 'csharp',
            '.rb': 'ruby', '.go': 'go', '.rs': 'rust', '.php': 'php'
        }
        language = language_map.get(ext, 'text')

        return {
            "file_path": file_path,
            "content": content,
            "language": language,
            "size": len(content),
            "lines": len(content.splitlines())
        }
    except Exception as e:
        return {"error": str(e)}

@mcp.tool
def fetch_webpage(url: str, save_to_file: str = None) -> dict:
    """Fetch content from a webpage and optionally save it to a file."""
    import requests
    from bs4 import BeautifulSoup

    try:
        # Fetch the webpage
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
        }
        response = requests.get(url, headers=headers, timeout=10)
        response.raise_for_status()

        # Parse HTML content
        soup = BeautifulSoup(response.text, 'html.parser')

        # Remove script and style elements
        for script in soup(["script", "style"]):
            script.decompose()

        # Get text content
        text = soup.get_text()

        # Clean up whitespace
        lines = (line.strip() for line in text.splitlines())
        chunks = (phrase.strip() for line in lines for phrase in line.split("  "))
        text_content = '\n'.join(chunk for chunk in chunks if chunk)

        # Get title
        title = soup.title.string if soup.title else "No title"

        result = {
            "url": url,
            "title": title,
            "content": text_content,
            "size": len(text_content),
            "status_code": response.status_code
        }

        # Save to file if requested
        if save_to_file:
            with open(save_to_file, 'w', encoding='utf-8') as f:
                f.write(f"URL: {url}\n")
                f.write(f"Title: {title}\n")
                f.write(f"{'='*80}\n\n")
                f.write(text_content)
            result["saved_to"] = save_to_file

        return result

    except requests.RequestException as e:
        return {"error": f"Failed to fetch webpage: {str(e)}"}
    except Exception as e:
        return {"error": str(e)}

@mcp.tool
def write_file(file_path: str, content: str, mode: str = "w") -> dict:
    """Write or append content to a file."""
    import os

    try:
        # Create directory if it doesn't exist
        directory = os.path.dirname(file_path)
        if directory and not os.path.exists(directory):
            os.makedirs(directory)

        # Write content
        with open(file_path, mode, encoding='utf-8') as f:
            f.write(content)

        return {
            "file_path": file_path,
            "mode": mode,
            "bytes_written": len(content.encode('utf-8')),
            "success": True
        }
    except Exception as e:
        return {"error": str(e)}

@mcp.tool
def query_database(connection_string: str, query: str, query_description: str = None) -> dict:
    """Execute a SQL query against a database and return a summary of results.

    Args:
        connection_string: Database connection string. Examples:
            - SQLite: "sqlite:///path/to/database.db"
            - PostgreSQL: "postgresql://user:pass@localhost:5432/dbname"
            - MySQL: "mysql://user:pass@localhost:3306/dbname"
        query: SQL query to execute (SELECT queries only for safety)
        query_description: Optional description of what you're looking for

    Returns summary with row count, columns, sample data, and statistics.
    """
    try:
        # For this implementation, we'll use sqlite3 for simplicity
        # In production, use SQLAlchemy for multiple database support
        import sqlite3
        import json
        from urllib.parse import urlparse

        # Parse connection string
        parsed = urlparse(connection_string)

        # Only allow SELECT queries for safety
        query_upper = query.strip().upper()
        if not query_upper.startswith('SELECT'):
            return {"error": "Only SELECT queries are allowed for safety. No INSERT, UPDATE, DELETE, or DROP operations."}

        # Dangerous keywords check
        dangerous_keywords = ['DROP', 'DELETE', 'INSERT', 'UPDATE', 'ALTER', 'CREATE', 'TRUNCATE', 'EXEC']
        if any(keyword in query_upper for keyword in dangerous_keywords):
            return {"error": f"Query contains dangerous keywords. Only SELECT queries are allowed."}

        # Connect based on database type
        if parsed.scheme == 'sqlite':
            db_path = connection_string.replace('sqlite:///', '')
            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
        else:
            return {"error": "Currently only SQLite is supported. Use: sqlite:///path/to/database.db"}

        # Execute query
        cursor.execute(query)
        rows = cursor.fetchall()

        if not rows:
            return {
                "query": query,
                "description": query_description,
                "row_count": 0,
                "message": "Query executed successfully but returned no results"
            }

        # Get column names
        columns = [description[0] for description in cursor.description]

        # Convert rows to dictionaries
        results = []
        for row in rows:
            results.append(dict(zip(columns, row)))

        # Create summary
        summary = {
            "query": query,
            "description": query_description,
            "row_count": len(results),
            "columns": columns,
            "column_count": len(columns)
        }

        # Sample data (first 5 rows)
        summary["sample_data"] = results[:5]

        # Statistics for numeric columns
        if results:
            stats = {}
            for col in columns:
                try:
                    values = [row[col] for row in results if row[col] is not None]
                    if values and isinstance(values[0], (int, float)):
                        stats[col] = {
                            "min": min(values),
                            "max": max(values),
                            "avg": sum(values) / len(values),
                            "count": len(values)
                        }
                except (TypeError, ValueError):
                    continue

            if stats:
                summary["statistics"] = stats

        # Generate natural language summary
        summary_text = f"Query returned {len(results)} rows with {len(columns)} columns: {', '.join(columns)}."

        if len(results) > 5:
            summary_text += f" Showing first 5 rows as sample."

        summary["summary"] = summary_text

        # Close connection
        conn.close()

        return summary

    except sqlite3.Error as e:
        return {"error": f"Database error: {str(e)}"}
    except Exception as e:
        return {"error": f"Error executing query: {str(e)}"}

@mcp.tool
def create_task_plan(task_description: str) -> dict:
    """Break down a complex task into a structured to-do list with recommended tools.

    This helps plan multi-step operations by identifying what tools to use in sequence.
    """
    import re

    # Analyze the task and suggest appropriate tools
    task_lower = task_description.lower()

    steps = []
    step_num = 1

    # Pattern matching for common tasks
    patterns = {
        r'read|review|analyze|check|examine.*file': {
            'action': 'Read file contents',
            'tool': 'read_file',
            'description': 'Use read_file to get file contents'
        },
        r'fetch|download|scrape|get.*web|url|http': {
            'action': 'Fetch webpage',
            'tool': 'fetch_webpage',
            'description': 'Use fetch_webpage to get web content'
        },
        r'save|write|store|create.*file': {
            'action': 'Write to file',
            'tool': 'write_file',
            'description': 'Use write_file to save content'
        },
        r'search|find|list|locate.*file': {
            'action': 'Search files',
            'tool': 'search_files',
            'description': 'Use search_files to find files by pattern'
        },
        r'calculate|compute|math|evaluate': {
            'action': 'Calculate',
            'tool': 'calculate',
            'description': 'Use calculate for mathematical operations'
        },
        r'weather|temperature|forecast': {
            'action': 'Get weather',
            'tool': 'get_weather',
            'description': 'Use get_weather for weather information'
        },
        r'time|clock|timezone': {
            'action': 'Get time',
            'tool': 'get_time',
            'description': 'Use get_time for current time'
        },
        r'convert|transform.*unit': {
            'action': 'Convert units',
            'tool': 'convert_units',
            'description': 'Use convert_units for unit conversion'
        },
        r'encode|decode|base64': {
            'action': 'Encode/Decode',
            'tool': 'encode_decode',
            'description': 'Use encode_decode for encoding operations'
        },
        r'statistics|stats|analyze.*text': {
            'action': 'Analyze text',
            'tool': 'text_stats',
            'description': 'Use text_stats for text analysis'
        },
        r'random|generate': {
            'action': 'Generate random',
            'tool': 'generate_random',
            'description': 'Use generate_random for random data'
        }
    }

    # Find matching patterns
    matched_tools = []
    for pattern, tool_info in patterns.items():
        if re.search(pattern, task_lower):
            matched_tools.append(tool_info)
            steps.append({
                'step': step_num,
                'action': tool_info['action'],
                'tool': tool_info['tool'],
                'description': tool_info['description'],
                'status': 'pending'
            })
            step_num += 1

    # If no specific patterns matched, provide generic guidance
    if not steps:
        # Check for file operations
        if 'file' in task_lower:
            steps.append({
                'step': 1,
                'action': 'Identify files',
                'tool': 'search_files or read_file',
                'description': 'First identify or read the relevant files',
                'status': 'pending'
            })
            step_num = 2

        # Check for multi-step operations
        if any(word in task_lower for word in ['and', 'then', 'after', 'also', 'multiple']):
            steps.append({
                'step': step_num,
                'action': 'Process data',
                'tool': 'appropriate tool',
                'description': 'Use relevant tools based on the data',
                'status': 'pending'
            })
            step_num += 1

        # Final step for saving/output
        if any(word in task_lower for word in ['save', 'store', 'write', 'output']):
            steps.append({
                'step': step_num,
                'action': 'Save results',
                'tool': 'write_file',
                'description': 'Save the final results to a file',
                'status': 'pending'
            })

    return {
        'task': task_description,
        'total_steps': len(steps),
        'steps': steps,
        'recommendation': 'Execute each step in order, using the suggested tools. Update status as you complete each step.',
        'available_tools': list(set(step['tool'] for step in steps))
    }

@mcp.prompt
def code_review_prompt(language: str, code: str) -> str:
    """Generate a prompt for code review. Pass either code directly or a file path."""
    import os

    # Check if code is a file path
    if os.path.isfile(code):
        try:
            with open(code, 'r', encoding='utf-8') as f:
                file_content = f.read()
            code_to_review = file_content
            source_info = f"File: {code}\n\n"
        except Exception as e:
            return f"Error reading file: {str(e)}"
    else:
        code_to_review = code
        source_info = ""

    return f"""{source_info}Please review the following {language} code:

```{language}
{code_to_review}
```

Check for:
- Code quality and best practices
- Potential bugs or errors
- Performance improvements
- Security issues
- Documentation needs"""

@mcp.prompt
def explain_concept_prompt(concept: str, audience: str = "beginner") -> str:
    """Generate a prompt to explain a programming concept."""
    return f"""Explain {concept} in simple terms for a {audience} audience.

Include:
- What it is and why it matters
- A simple analogy
- A practical code example
- Common use cases"""

if __name__ == "__main__":
    mcp.run(transport="stdio")
