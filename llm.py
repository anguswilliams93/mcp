import asyncio
from fastmcp import Client
import os
import json
import requests
from dotenv import load_dotenv

async def main():

    load_dotenv()  # Load environment variables from .env file
    # Get API key from environment
    api_key =  os.getenv("OPENROUTER_API_KEY")
    if not api_key:
        print("Error: OPENROUTER_API_KEY not found in environment variables")
        return

    # Connect to your MCP server
    mcp_client = Client("server.py")

    async with mcp_client:
        # Get available tools
        tools = await mcp_client.list_tools()

        # Convert MCP tools to function format
        openai_tools = []
        for tool in tools:
            openai_tools.append({
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.inputSchema
                }
            })

        # Chat loop
        messages = [
            {"role": "system", "content": """You are a helpful AI assistant with access to various tools.

When asked to code review files:
1. Use the read_file tool to read the file contents
2. Analyze the code for quality, bugs, performance, and security
3. Provide specific, actionable feedback

When asked to list files:
- Use search_files tool to find matching files

You have access to tools for file operations, calculations, weather, time, and more. Use them proactively to answer questions thoroughly."""}
        ]

        print("Gemini MCP Chat via OpenRouter (type 'exit' to quit)")
        print("=" * 50)

        while True:
            user_input = input("\nYou: ")
            if user_input.lower() in ["exit", "quit"]:
                break

            messages.append({"role": "user", "content": user_input})

            # Call OpenRouter API directly
            response = requests.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json"
                },
                json={
                    "model": "google/gemini-2.0-flash-exp:free",
                    "messages": messages,
                    "tools": openai_tools
                }
            )

            data = response.json()

            # Check for errors in response
            if "error" in data:
                print(f"\n❌ Error: {data['error']}")
                continue

            if "choices" not in data or len(data["choices"]) == 0:
                print(f"\n❌ Unexpected response: {data}")
                continue

            message = data["choices"][0]["message"]

            # Check for tool calls
            if "tool_calls" in message and message["tool_calls"]:
                messages.append(message)

                for tool_call in message["tool_calls"]:
                    tool_name = tool_call["function"]["name"]
                    tool_args = json.loads(tool_call["function"]["arguments"])

                    print(f"\n🔧 Calling tool: {tool_name}")
                    print(f"   Parameters: {tool_args}")

                    # Execute MCP tool
                    result = await mcp_client.call_tool(tool_name, tool_args)

                    # Extract content from CallToolResult
                    result_content = result.content if hasattr(result, 'content') else str(result)
                    if isinstance(result_content, list):
                        # If content is a list of content blocks, extract text
                        result_text = " ".join(
                            block.text if hasattr(block, 'text') else str(block)
                            for block in result_content
                        )
                    else:
                        result_text = str(result_content)

                    # Add result to messages
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tool_call["id"],
                        "content": result_text
                    })

                # Get final response after tool execution
                response = requests.post(
                    "https://openrouter.ai/api/v1/chat/completions",
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json"
                    },
                    json={
                        "model": "google/gemini-2.0-flash-exp:free",
                        "messages": messages,
                        "tools": openai_tools
                    }
                )

                data = response.json()
                message = data["choices"][0]["message"]

                if message.get("content"):
                    print(f"\nAssistant: {message['content']}")
                    messages.append({"role": "assistant", "content": message["content"]})
            else:
                # Direct answer without tools
                print(f"\nAssistant: {message['content']}")
                messages.append({"role": "assistant", "content": message["content"]})

if __name__ == "__main__":
    asyncio.run(main())
